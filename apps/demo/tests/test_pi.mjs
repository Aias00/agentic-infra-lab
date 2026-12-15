// Run with the pinned dependencies in .out/kind/pi-build after building the client layer.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { createInterface } from "node:readline";
import { test } from "node:test";

const source = readFileSync(new URL("../ail_demo/pi.mjs", import.meta.url), "utf8");
const cwd = new URL("../../../.out/kind/pi-build/", import.meta.url);
const skip = !existsSync(new URL("node_modules/@earendil-works/pi-agent-core", cwd)) && "Build the Pi client first";

test("Pi resumes a broken diagnosis from the tool result without replaying the tool", { timeout: 10000, skip }, async t => {
  const requests = [];
  const server = createServer(async (req, res) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    requests.push({ path: req.url, trace: req.headers.traceparent, ...JSON.parse(body) });
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    const delta = (value, reason) => res.write("data: " + JSON.stringify({
      choices: [{ index: 0, delta: value, finish_reason: reason }],
    }) + "\n\n");
    if (requests.length === 1) {
      delta({ role: "assistant", tool_calls: [{ index: 0, id: "test-call", type: "function",
        function: { name: "mcp__tools__deployment", arguments: "{}" } }] }, "tool_calls");
    } else if (requests.length === 2) {
      delta({ role: "assistant", content: "partial" }, null);
      setTimeout(() => res.destroy(), 30);
      return;
    } else {
      delta({ role: "assistant", content: "complete" }, "stop");
    }
    res.end("data: [DONE]\n\n");
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const child = spawn(process.execPath, ["--input-type=module", "-e", source], { cwd, env: {} });
  t.after(() => child.kill());
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  async function exchange(message) {
    child.stdin.write(JSON.stringify(message) + "\n");
    return JSON.parse((await lines.next()).value);
  }
  assert.deepEqual(await exchange({
    model: "demo", traceparent: "trace", systemPrompt: "check", diagnosis: true,
    url: `http://127.0.0.1:${server.address().port}/session/v1`,
    tools: [{ name: "deployment", inputSchema: { type: "object", properties: {} } }],
  }), { type: "ready" });
  assert.deepEqual(await exchange({ prompt: "diagnose" }),
    { type: "call", id: "test-call", name: "deployment", args: {} });
  assert.deepEqual(await exchange({ content: [{ type: "text", text: "ready" }] }),
    { type: "done", text: "complete" });
  assert.equal(requests.length, 3);
  assert.deepEqual(requests[1], requests[2]);
  assert.equal(requests[2].messages.at(-1).role, "tool");
  assert.equal(requests[0].path, "/session/v1/chat/completions");
  assert.equal(requests[0].trace, "trace");
  assert.equal(requests[0].max_tokens, 768);
  assert.equal(requests[0].store, undefined);
  assert.deepEqual(requests[0].tools.map(tool => tool.function.name), ["mcp__tools__deployment"]);
});
