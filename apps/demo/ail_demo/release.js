import MarkdownIt from "/static/vendor/markdown-it-15.0.3.mjs";
import {changes, lang} from "/static/locale.js";
import {t} from "./lab.js";
import {releaseEvidence, sandboxBackend, modelGateway, agentHarness} from "/static/topology-data.mjs";
import {mountTopology} from "/static/topology.js";
import {renderModelUsage} from "/static/model-usage.js";

// Keep model output inert: escape embedded HTML and show image descriptions without fetching them.
const markdown = new MarkdownIt({html: false});
markdown.renderer.rules.image = (tokens, index) => markdown.utils.escapeHtml(tokens[index].content);
let renderedSummary = "";

const byId = id => document.getElementById(id);
const preview = document.body.hasAttribute("data-release-preview");
const stateNames = {
  idle: "rollout.wait", diagnosing: "rollout.diagnosing", awaiting_confirmation: "rollout.awaiting_confirmation",
  healthy: "rollout.healthy", repairing: "rollout.repairing", repaired: "rollout.repaired",
  resetting: "rollout.resetting", reset_done: "rollout.reset_done", failed: "rollout.failed"
};
const tones = {
  awaiting_confirmation: "warn", reset_done: "warn", healthy: "good", repaired: "good", failed: "bad"
};
const busy = new Set(["diagnosing", "repairing", "resetting"]);
let current = {state: "idle"};
let connected = false;
let submitting = false;
let revision = 0;
const updateTopology = mountTopology("release", t);

let lastError;
function showError(code, detail) {
  lastError = [code, detail];
  const message = code ? t(code) : detail ?? "";
  byId("error").textContent = message;
  byId("error").hidden = !message;
}

// Rows follow backend timestamps. Keep each disclosure node when a poll updates its timing.
const activities = {
  diagnose: ["rollout.run_agent", "release-console → DeepSeek Harness"],
  runtime: ["rollout.runtime", "release-console → DeepSeek Harness"],
  close_runtime: ["rollout.close_runtime", "release-console → DeepSeek Harness"],
  model: ["rollout.inference", "Agentgateway → Model API"],
  agent_tool: ["rollout.tools", "DeepSeek Harness → Agentgateway → release-reader"],
  retry: ["rollout.retry", "release-console → DeepSeek Harness"],
  snapshot: ["rollout.capture", "release-console → Agentgateway → release-reader"],
  reader: ["rollout.read", "release-console → Agentgateway → release-reader → Kubernetes"],
  sandbox: ["rollout.validate", "release-console → OpenSandbox / gVisor"],
  allocate: ["rollout.allocate", "OpenSandbox → gVisor"],
  execute: ["rollout.execute", "gVisor → python3"],
  dispose: ["rollout.dispose", "release-console → OpenSandbox"],
  propose: ["rollout.propose", "release-console → UI"],
  approval: ["rollout.approval", "UI → release-console"],
  patch: ["rollout.patch", "release-console → release-writer → Kubernetes"],
  verify: ["rollout.verify", "release-console → Kubernetes / checkout"],
  http: ["rollout.http_check", "release-console → checkout Service"],
  reset: ["rollout.reset", "UI → release-console"],
  inject: ["rollout.inject", "release-console → release-writer → Kubernetes"]
};
const toolLabels = {
  deployment: "rollout.read_deployment", pods: "rollout.read_pods",
  events: "rollout.read_events", endpoints: "rollout.read_endpoints"
};
const duration = ms => ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(1) + " s";
function traceFinding(row) {
  const d = row.detail;
  if (!d) return "";
  if (d.waiting_for_quota) return t("step.sandbox.queue");
  if (d.probe_port != null) return t("rollout.trace_replicas", {ready: d.ready, desired: d.desired, port: d.probe_port});
  if (d.pods) return t("rollout.trace_pods", {ready: d.pods.filter(pod => pod.ready).length, count: d.pods.length});
  if (d.events) return t("rollout.trace_events", {count: d.events.length});
  if (d.before != null) return `${d.before} → ${d.after}`;
  if (d.ready_endpoints != null) return t("rollout.trace_endpoints", {count: d.ready_endpoints});
  if (d.http_status) return "HTTP " + d.http_status;
  return "";
}
let shownTrace;
const callNodes = new Map();
function showTimeline(data) {
  const rows = data.timeline ?? [];
  const list = byId("call-list");
  if (shownTrace !== data.trace) {
    callNodes.clear();
    list.replaceChildren();
    shownTrace = data.trace;
  }
  byId("trace-empty").hidden = Boolean(rows.length) || preview;
  byId("release-phases").hidden = !rows.length;
  byId("call-count").textContent = data.steps?.length ? t("rollout.call_count", {count: data.steps.length}) : "";
  for (const phase of document.querySelectorAll("[data-phase]")) {
    const step = rows.findLast(row => row.kind === phase.dataset.phase);
    phase.dataset.state = step?.state ?? "idle";
  }
  const total = Math.max(1, ...rows.map(row => row.start + row.ms));
  for (const [index, row] of rows.entries()) {
    let item = callNodes.get(row.id);
    if (!item) {
      item = document.createElement("li");
      item.innerHTML = '<details><summary><span class="call-title"></span><span class="call-time"></span><span class="call-route"></span><span class="call-meter" aria-hidden="true"><i></i></span><span class="call-finding"></span></summary><pre></pre></details>';
      callNodes.set(row.id, item);
    }
    if (list.children[index] !== item) list.insertBefore(item, list.children[index] ?? null);
    item.dataset.kind = row.kind;
    item.dataset.child = Boolean(row.parent);
    item.dataset.state = row.state;
    const [key, route] = activities[row.kind];
    const toolKey = toolLabels[row.operation];
    const title = toolKey ? t(toolKey) + " · " + row.operation : t(key) + (row.operation ? " · " + row.operation : "");
    item.querySelector(".call-title").textContent = title;
    item.querySelector(".call-route").textContent = row.kind === "model" ? modelGateway(data.model_gateway, data.harness).request :
      route.replaceAll("OpenSandbox", sandboxBackend(data.sandbox_backend).name)
        .replaceAll("DeepSeek Harness", agentHarness(data.harness));
    const finding = item.querySelector(".call-finding");
    finding.textContent = traceFinding(row);
    finding.hidden = !finding.textContent;
    const stateLabel = {running: "rollout.in_progress", failed: "rollout.failed", sent: "rollout.sent"}[row.state];
    item.querySelector(".call-time").textContent = row.state === "sent" ? t(stateLabel) :
      (stateLabel ? t(stateLabel) + " · " : "") + duration(row.ms);
    const bar = item.querySelector("i");
    bar.style.marginLeft = Math.max(0, 100 * row.start / total) + "%";
    bar.style.width = 100 * row.ms / total + "%";
    const start = t("rollout.trace_start", {time: duration(row.start)});
    const payload = row.detail == null ? "" : "\n" + JSON.stringify(row.detail, null, 2);
    const detail = item.querySelector("pre");
    if (detail.textContent !== start + payload) detail.textContent = start + payload;
  }
}

function show(data) {
  current = data;
  const sandbox = sandboxBackend(data.sandbox_backend);
  byId("sandbox-backend").hidden = preview;
  byId("sandbox-backend").textContent = `${agentHarness(data.harness)} · ${t("rollout.sandbox")} · ${sandbox.name} · gVisor` +
    (data.model_gateway === "hiroute" ? " · HiRoute" : "");
  byId("sandbox-runtime").textContent = `${sandbox.name} / gVisor`;
  byId("agent-harness").textContent = agentHarness(data.harness);
  updateTopology({...releaseEvidence(data), model_gateway: data.model_gateway, sandbox_backend: data.sandbox_backend, harness: data.harness, simulated: preview}, lang);
  byId("release-intro").hidden = preview;
  byId("release-preview").hidden = !preview;
  byId("release-task").hidden = preview;
  byId("status").closest(".release-grid").hidden = preview && !data.trace;
  byId("status").textContent = t(stateNames[data.state] ?? data.state);
  byId("state-line").dataset.tone = tones[data.state] ?? "neutral";
  const message = data.summary_message;
  const summary = message ? t(message.k, message.v) : (data.summary ?? "").replace(/<think\b[^>]*>[\s\S]*?<\/think\s*>/gi, "")
    .replace(/^\s*<\/think\s*>\s*/i, "").trim();
  const output = byId("summary");
  output.lang = message ? lang : data.language ?? "";
  if (summary !== renderedSummary) {
    output.innerHTML = markdown.render(summary);
    output.hidden = !summary;
    renderedSummary = summary;
  }
  showError(data.error_code, data.error);
  for (const id of ["diagnose", "reset", "repair"]) {
    byId(id).disabled = preview || !connected || submitting || data.busy || busy.has(data.state) ||
      (id === "repair" && data.state !== "awaiting_confirmation");
  }
  const d = data.result?.deployment ?? data.evidence?.deployment;
  byId("replicas").textContent = d ? `${d.ready}/${d.desired}` : "—";
  byId("probe").textContent = d?.probe_port ?? "—";
  byId("endpoints").textContent = data.result?.ready_endpoints ?? data.evidence?.endpoints?.ready_endpoints ?? "—";
  byId("release-facts").hidden = !d && data.result?.ready_endpoints == null && data.evidence?.endpoints?.ready_endpoints == null;
  byId("proposal").hidden = preview || data.state !== "awaiting_confirmation" || !data.proposal;
  byId("change").textContent = data.proposal ? `${data.proposal.before} → ${data.proposal.after}` : "";
  byId("service-check").hidden = !data.result?.http_status;
  byId("service-check").textContent = data.result?.http_status ? t("rollout.http", {status: data.result.http_status}) : "";
  byId("trace-line").hidden = preview || !data.trace || data.state.startsWith("reset");
  byId("trace-id").textContent = data.trace ?? "";
  byId("trace").hidden = !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  if (/^[0-9a-f]{32}$/.test(data.trace)) byId("trace").href = "http://127.0.0.1:16686/jaeger/trace/" + data.trace;
  else byId("trace").removeAttribute("href");
  byId("sandbox-line").hidden = !data.sandbox_id;
  byId("sandbox").textContent = data.sandbox_id ?? "";
  showTimeline(data);
  renderModelUsage(byId("model-usage"), data.model_usage, t, lang, preview);
  const evidence = {};
  if (data.result) evidence[t("rollout.verification")] = data.result;
  if (Object.keys(data.evidence ?? {}).length) {
    evidence[t("rollout.diagnosis_snapshot")] = {cluster: data.evidence, sandbox: data.report};
  }
  byId("release-evidence").hidden = !Object.keys(evidence).length;
  byId("evidence").textContent = JSON.stringify(evidence, null, 2);
}

async function refresh() {
  const expected = revision;
  if (submitting) return;
  try {
    const response = await fetch("state", {cache: "no-store"});
    const data = await response.json();
    if (expected !== revision || submitting) return;
    if (response.ok) {
      connected = true;
      show(data);
    }
    else showError(data.code ?? "rollout.fetch_error", data.error);
  } catch {
    if (expected === revision && !submitting) showError("rollout.connection");
  }
}

for (const action of ["diagnose", "repair", "reset"]) byId(action).addEventListener("click", async () => {
  if (submitting) return;
  revision += 1;
  submitting = true;
  show(current);
  let error;
  try {
    const response = await fetch("actions/" + action, {
      method: "POST", headers: {"Content-Type": "application/json", "X-Release-Console": "1"},
      body: JSON.stringify({language: lang, trace: current.trace, question: byId("question").value})
    });
    const result = await response.json();
    if (response.ok) show(result);
    else error = [result.code ?? "rollout.submit_error", result.error];
  } catch {
    error = ["rollout.submit_error"];
  } finally {
    submitting = false;
    show(current);
    if (error) showError(...error);
  }
});

async function poll() {
  await refresh();
  setTimeout(poll, 1000);
}
changes.addEventListener("change", () => {
  const error = lastError;
  show(current);
  if (error) showError(...error);
});
show(current);
poll();
