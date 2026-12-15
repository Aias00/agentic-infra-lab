import test from "node:test";
import assert from "node:assert/strict";
import {imageEvidence, releaseEvidence, sandboxBackend, modelGateway, agentHarness} from "../ail_demo/static/topology-data.mjs";

test("photo edges require evidence from the displayed job", () => {
  const job = {
    trace_id: "job",
    origin: "page",
    sandbox_id: "box",
    backend_real: false,
    pipeline: [{id: "sandbox", state: "done"}, {id: "image", state: "done"}],
  };
  const trace = {id: "old", data: {rows: [{label: {k: "tl.turn"}, status: "200"}]}};
  assert.deepEqual(imageEvidence(job, trace).edges, {entry: "observed", provision: "observed"});
  const current = imageEvidence(job, {
    ...trace, id: "job",
    data: {rows: [{label: {k: "tl.turn"}, status: "200"}, {label: {k: "tl.edit"}, status: "403"}]},
  });
  assert.equal(current.edges.model, "observed");
  assert.equal(current.edges.imageTool, "failed");
  assert.equal(current.edges.provider, undefined);
  assert.equal(current.sandbox, "box");
});

test("without Jaeger the harness records a tool attempt without claiming upstream success", () => {
  const {edges} = imageEvidence({sandbox_id: "warm", prepared: true, steps: [{tool: "sandbox_command_run"}]});
  assert.deepEqual(edges, {agent: "attempted", sandboxTool: "attempted"});
});

test("release topology uses verification evidence and never infers a call from readiness alone", () => {
  const evidence = {pods: {pods: [{name: "checkout-old", ready: false}]}, endpoints: {ready_endpoints: 0}};
  assert.deepEqual(releaseEvidence({evidence}).pods, evidence.pods.pods);
  assert.equal(releaseEvidence({evidence}).readyEndpoints, 0);
  const result = {ready_endpoints: 1, pod_endpoints: [{name: "checkout-new", ready: true}]};
  const verified = releaseEvidence({evidence, result, timeline: [{kind: "patch", state: "done"}]});
  assert.deepEqual(verified.pods, result.pod_endpoints);
  assert.equal(verified.edges.write, "observed");
  assert.equal(verified.edges.checkout, undefined);
  assert.equal(releaseEvidence({result: {...result, http_status: 200}}).edges.checkout, "observed");
});

test("a rejected release read only marks the attempted call as failed", () => {
  const {edges} = releaseEvidence({timeline: [{kind: "reader", state: "failed"}]});
  assert.equal(edges.read, "failed");
  assert.equal(edges.readApi, undefined);
});

test("backend metadata follows the selected sandbox manager", () => {
  const initial = sandboxBackend();
  assert.equal(initial.name, "OpenSandbox");
  assert.equal(initial.namespace, "opensandbox");
  const alternate = sandboxBackend("agent-sandbox");
  assert.equal(alternate.name, "Kubernetes Agent Sandbox");
  assert.equal(alternate.namespace, "ail-agent-sandbox");
  assert.equal(alternate.resource, "SandboxClaim");
  assert.equal(alternate.execute, "sandboxd · gRPC / REST");
  assert.equal(sandboxBackend("opensandbox").name, "OpenSandbox");
});

test("direct model observations leave MCP gateway evidence independent", () => {
  assert.equal(modelGateway("hiroute").direct, true);
  assert.equal(modelGateway().direct, false);
  const job = {model_usage: [{ok: true}], trace_id: "job"};
  assert.deepEqual(imageEvidence(job, null, "hiroute").edges, {model: "observed"});
  assert.deepEqual(releaseEvidence({model_gateway: "hiroute", model_usage: [{ok: true}]}).edges,
    {model: "observed"});
  const trace = {id: "job", data: {rows: [{label: {k: "tl.turn"}, status: "200"}]}};
  assert.deepEqual(imageEvidence(job, trace, "hiroute").edges, {model: "observed"});
  const release = releaseEvidence({model_gateway: "hiroute", timeline: [{kind: "model", state: "done"}]});
  assert.deepEqual(release.edges, {model: "observed"});
  assert.deepEqual(imageEvidence({model_usage: [{ok: false}]}, null, "hiroute").edges, {model: "failed"});
  assert.deepEqual(imageEvidence({model_usage: [{}]}, null, "hiroute").edges, {});
});

test("harness metadata follows the selected agent engine", () => {
  assert.equal(agentHarness(), "DeepSeek Harness");
  assert.equal(agentHarness("deepseek"), "DeepSeek Harness");
  assert.equal(agentHarness("pi"), "Pi");
  assert.equal(modelGateway("hiroute", "pi").request, "Pi → HiRoute → Model API");
  assert.equal(modelGateway("hiroute").request, "DeepSeek Harness → HiRoute → Model API");
  assert.equal(modelGateway("agentgateway", "pi").request, "Agentgateway → Model API");
});
