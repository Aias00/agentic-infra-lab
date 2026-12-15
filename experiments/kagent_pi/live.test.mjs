// Uses the pinned Pi dependencies built by hack/local/pi-image.sh.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { once } from "node:events";
import { test } from "node:test";

const source = readFileSync(new URL("./live.mjs", import.meta.url), "utf8");
const cwd = new URL("../../.out/kind/pi-build/", import.meta.url);
const skip = !existsSync(new URL("node_modules/@earendil-works/pi-agent-core", cwd)) && "Build pinned Pi dependencies first";
const traceparent = "00-11111111111111111111111111111111-2222222222222222-01";
const names = ["deployment", "pods", "events", "endpoints"];

async function fixture(t, mode = "complete") {
  const calls = [], models = [];
  let attempts = 0;
  const server = createServer(async (req, res) => {
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const body = JSON.parse(raw);
    assert.equal(req.headers.authorization, "Bearer kagent-credential-injected");
    if (req.url === "/list") {
      calls.push([req.url, body]);
      if (mode === "redirect") { res.writeHead(302, { Location: "/private" }); res.end(); return; }
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ tools: [...names, "write"].map(name => ({ name,
        inputSchema: { type: "object", properties: {}, additionalProperties: false } })) }));
      return;
    }
    if (req.url === "/call") {
      calls.push([req.url, body]);
      assert.ok(names.includes(body.name));
      assert.deepEqual(body.arguments, {});
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ content: [{ type: "text", text: JSON.stringify({ tool: body.name, probe_port: 8081, container_port: 8080 }) }] }));
      return;
    }
    assert.equal(req.url, "/v1/chat/completions");
    models.push({ ...body, trace: req.headers.traceparent });
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    const delta = (value, reason, usage) => res.write("data: " + JSON.stringify({
      choices: [{ index: 0, delta: value, finish_reason: reason }], ...(usage ? { usage } : {}),
    }) + "\n\n");
    if (++attempts === 1) {
      delta({ role: "assistant", tool_calls: [{ index: 0, id: "call-deployment", type: "function",
        function: { name: "mcp__tools__deployment", arguments: mode === "arguments" ? '{"extra":"bad"}' : "{}" } }] },
      "tool_calls", { prompt_tokens: 20, completion_tokens: 8, total_tokens: 28, prompt_tokens_details: { cached_tokens: 5 } });
    } else if ((mode === "retry" && attempts === 2) || mode === "twice") {
      delta({ role: "assistant", content: "private partial" }, null);
      setTimeout(() => res.destroy(), 20);
      return;
    } else {
      delta({ role: "assistant", content: "Probe 8081 differs from container 8080." }, "stop");
    }
    res.end("data: [DONE]\n\n");
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const url = `http://127.0.0.1:${server.address().port}`;
  const child = spawn(process.execPath, ["--input-type=module", "-e", source], { cwd,
    env: { AIL_PI_MODEL: "demo", AIL_PI_BASE_URL: url + "/v1", AIL_PI_TOOLS_URL: url } });
  t.after(() => child.kill());
  let stdout = "", stderr = "";
  child.stdout.on("data", chunk => stdout += chunk);
  child.stderr.on("data", chunk => stderr += chunk);
  child.stdin.end(JSON.stringify({ prompt: JSON.stringify({ prompt: "Exact user prompt", systemPrompt: "Exact system prompt", traceparent }) }) + "\n");
  const [code] = await once(child, "close");
  return { code, stdout, stderr, calls, models };
}

test("live Pi uses scoped MCP tools and returns console events and available usage", { skip, timeout: 10000 }, async t => {
  const result = await fixture(t);
  assert.equal(result.code, 0, result.stderr);
  const out = JSON.parse(JSON.parse(result.stdout).text);
  assert.equal(out.summary, "Probe 8081 differs from container 8080.");
  assert.equal(result.stdout.trim().split("\n").length, 1);
  assert.equal(result.stderr, "");
  assert.equal(result.models.length, 2);
  assert.deepEqual(result.calls.map(([path]) => path), ["/list", "/call"]);
  assert.ok(result.calls.every(([, args]) => args.traceparent === traceparent));
  assert.equal(result.models[0].messages[0].content, "Exact system prompt");
  assert.deepEqual(result.models[0].messages[1].content, [{ type: "text", text: "Exact user prompt" }]);
  assert.deepEqual(result.models[0].tools.map(tool => tool.function.name), names.map(name => "mcp__tools__" + name));
  assert.equal(result.models[0].max_tokens, 768);
  assert.equal(result.models[0].store, undefined);
  assert.equal(result.models[0].trace, traceparent);
  assert.ok(Number.isSafeInteger(out.events[0].at_ms));
  assert.ok(Number.isSafeInteger(out.events[1].at_ms));
  assert.ok(out.events[1].at_ms >= out.events[0].at_ms);
  assert.deepEqual(out.events[0], { at_ms: out.events[0].at_ms, type: "tool/call", data: { name: "mcp__tools__deployment", callId: "call-deployment", arguments: "{}" } });
  assert.equal(out.events[1].type, "tool/result");
  assert.equal(out.events[1].data.message.toolCallId, "call-deployment");
  assert.equal(out.events[1].data.message.isError, false);
  assert.deepEqual({ ...out.usage[0], elapsed_ms: 0 }, { model: "demo", ok: true, elapsed_ms: 0,
    input_tokens: 20, output_tokens: 8, total_tokens: 28, cached_tokens: 5 });
  assert.equal(out.usage[1].input_tokens, undefined);
  assert.equal(out.usage[1].ok, true);
});

test("a truncated diagnosis resumes once without repeating the completed tool", { skip, timeout: 10000 }, async t => {
  const result = await fixture(t, "retry");
  assert.equal(result.code, 0, result.stderr);
  const out = JSON.parse(JSON.parse(result.stdout).text);
  assert.equal(result.models.length, 3);
  assert.deepEqual(result.models[1], result.models[2]);
  assert.equal(result.calls.filter(([path]) => path === "/call").length, 1);
  assert.deepEqual(out.usage.map(row => row.ok), [true, false, true]);
  assert.equal(out.events.length, 2);
});

test("a second truncated response fails without disclosing provider output", { skip, timeout: 10000 }, async t => {
  const result = await fixture(t, "twice");
  assert.equal(result.code, 1);
  assert.equal(result.models.length, 3);
  assert.equal(result.stdout, "");
  assert.equal(result.stderr, "Pi live turn failed\n");
});

test("nonempty arguments never reach the tool bridge", { skip, timeout: 10000 }, async t => {
  const result = await fixture(t, "arguments");
  assert.equal(result.calls.filter(([path]) => path === "/call").length, 0);
  if (!result.code) {
    const out = JSON.parse(JSON.parse(result.stdout).text);
    assert.equal(out.events.length, 0);
  }
});

test("tool bridge redirects are rejected before calling the model", { skip, timeout: 10000 }, async t => {
  const result = await fixture(t, "redirect");
  assert.equal(result.code, 1);
  assert.equal(result.models.length, 0);
  assert.equal(result.stdout, "");
  assert.equal(result.stderr, "Pi live turn failed\n");
  assert.equal(result.calls.length, 1);
});
