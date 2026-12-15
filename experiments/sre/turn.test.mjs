// Exercise the real pinned Pi Agent Core with local model and evidence servers.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { test } from "node:test";

const source = readFileSync(new URL("./turn.mjs", import.meta.url), "utf8");
const cwd = new URL("../../.out/kind/pi-build/", import.meta.url);
const skip = !existsSync(new URL("node_modules/@earendil-works/pi-agent-core", cwd)) && "Build pinned Pi dependencies first";
const roles = ["kubernetes", "metrics", "logs"];
const runId = "a".repeat(32);
const evidence = role => ({
  role, namespace: "ail-sre", collected_at: "2026-12-15T15:00:00Z",
  ...(role === "kubernetes" ? { source: "Kubernetes API", deployments: [{ name: "inventory", desired: 1, ready: 0, container_port: 8080, probe_port: 8081 }], inventory_service: { ready_endpoints: 0 } }
    : role === "metrics" ? { source: "Prometheus", window_seconds: 120, requests_by_status: { 200: 5, 503: 10 }, total_requests: 15, error_ratio: 0.6667 }
      : { source: "Loki", entries: [{ timestamp_ns: "123456789", status: 503, dependency: "inventory", error: "inventory_unavailable" }], count: 1 }),
});

async function fixture(t, { role = "kubernetes", phase = "inspect", mode = "complete", reports } = {}) {
  const models = [], observations = [];
  const server = createServer(async (request, response) => {
    let raw = "";
    for await (const chunk of request) raw += chunk;
    const body = JSON.parse(raw);
    assert.equal(request.headers.authorization, "Bearer kagent-credential-injected");
    if (request.url === "/observe") {
      observations.push(body);
      if (mode === "redirect") { response.writeHead(302, { Location: "/private" }); response.end(); return; }
      if (mode === "evidence-error") { response.writeHead(500); response.end("secret-provider-message"); return; }
      response.setHeader("Content-Type", "application/json");
      response.end(JSON.stringify(evidence(mode === "cross-evidence" ? "logs" : role)));
      return;
    }
    assert.equal(request.url, "/v1/chat/completions");
    models.push(body);
    response.writeHead(mode === "model-error" ? 500 : 200, { "Content-Type": "text/event-stream" });
    if (mode === "model-error") { response.end("secret-provider-message"); return; }
    const emit = (delta, reason) => response.write("data: " + JSON.stringify({ choices: [{ index: 0, delta, finish_reason: reason }] }) + "\n\n");
    if (phase === "inspect" && (models.length === 1 || mode === "repeat" && models.length === 2)) {
      emit({ role: "assistant", tool_calls: [{ index: 0, id: "tool-" + models.length, type: "function",
        function: { name: "inspect_" + role, arguments: mode === "arguments" ? '{"target":"unrelated"}' : "{}" } }] }, "tool_calls");
    } else {
      emit({ role: "assistant", content: phase === "review" ? "The inventory probe is 8081, the container is 8080 and endpoints are empty. Orders return 503. Confirm the serving port and correct the probe to 8080." : "Observed " + role + " evidence only." }, "stop");
    }
    response.end("data: [DONE]\n\n");
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const url = "http://127.0.0.1:" + server.address().port;
  const child = spawn(process.execPath, ["--input-type=module", "-e", source], { cwd,
    env: { AIL_PI_ROLE: role, AIL_PI_MODEL: "test-model", AIL_PI_BASE_URL: url + "/v1", AIL_PI_TOOLS_URL: url } });
  t.after(() => child.kill());
  let stdout = "", stderr = "";
  child.stdout.on("data", b => stdout += b);
  child.stderr.on("data", b => stderr += b);
  const config = { phase, language: "zh", run_id: runId, ...(phase === "review" ? { reports: reports ?? roles.map(role => ({ role, summary: role + " report", evidence: evidence(role) })) } : {}) };
  child.stdin.end(JSON.stringify({ prompt: JSON.stringify(config) }) + "\n");
  const [code] = await once(child, "close");
  return { code, stdout, stderr, models, observations };
}

for (const role of roles) {
  test(role + " uses exactly its assigned evidence tool", { skip, timeout: 10000 }, async t => {
    const result = await fixture(t, { role });
    assert.equal(result.code, 0, result.stderr);
    assert.equal(result.stderr, "");
    const out = JSON.parse(JSON.parse(result.stdout).text);
    assert.deepEqual(out, { role, summary: "Observed " + role + " evidence only.", model_calls: 2, tool_calls: 1, evidence: evidence(role) });
    assert.deepEqual(result.observations, [{ role, run_id: runId }]);
    assert.deepEqual(result.models[0].tools.map(t => t.function.name), ["inspect_" + role]);
    assert.match(result.models[0].messages[0].content, /Simplified Chinese/);
    assert.equal(result.models[0].max_tokens, 400);
    assert.equal(result.models[0].store, undefined);
    assert.equal(result.stdout.trim().split("\n").length, 1);
  });
}

test("the same Kubernetes Agent reviews all reports without tools", { skip, timeout: 10000 }, async t => {
  const result = await fixture(t, { phase: "review" });
  assert.equal(result.code, 0, result.stderr);
  const out = JSON.parse(JSON.parse(result.stdout).text);
  assert.equal(out.role, "kubernetes");
  assert.equal(out.model_calls, 1);
  assert.equal(out.tool_calls, 0);
  assert.equal(out.evidence, null);
  assert.equal(result.observations.length, 0);
  assert.ok(!result.models[0].tools?.length);
  for (const role of roles) assert.match(JSON.stringify(result.models[0].messages), new RegExp(role + " report"));
  assert.equal(result.models[0].max_tokens, 700);
});

test("metrics and logs cannot perform review", { skip, timeout: 10000 }, async t => {
  for (const role of ["metrics", "logs"]) {
    const result = await fixture(t, { role, phase: "review" });
    assert.equal(result.code, 1);
    assert.equal(result.models.length, 0);
    assert.equal(result.observations.length, 0);
  }
});

test("review requires one report for each role and matching evidence", { skip, timeout: 10000 }, async t => {
  const reports = roles.map(role => ({ role, summary: "report", evidence: evidence("logs") }));
  const result = await fixture(t, { phase: "review", reports });
  assert.equal(result.code, 1);
  assert.equal(result.models.length, 0);
  assert.equal(result.observations.length, 0);
});

for (const mode of ["arguments", "repeat", "cross-evidence", "evidence-error", "redirect", "model-error"]) {
  test(mode + " fails without publishing a partial diagnosis", { skip, timeout: 10000 }, async t => {
    const result = await fixture(t, { mode });
    assert.equal(result.code, 1);
    assert.equal(result.stdout, "");
    assert.equal(result.stderr, "SRE Pi turn failed\n");
    assert.equal(result.observations.length, ["arguments", "model-error"].includes(mode) ? 0 : 1);
    assert.ok(result.models.length <= 4);
  });
}
