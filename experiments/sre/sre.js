// The server's observations drive every status and timer on this page.
const roles = ["kubernetes", "metrics", "logs"];
const $ = id => document.getElementById(id);
const tables = Object.fromEntries(await Promise.all(["en", "zh"].map(async language => {
  const response = await fetch(`strings.${language}.json`);
  if (!response.ok) throw Error("Language table unavailable");
  return [language, await response.json()];
})));
let language = "en";
try { language = localStorage.getItem("ail-lang") === "zh" ? "zh" : "en"; } catch { /* Keep this page usable. */ }
let current = { state: "idle", agents: [], review: { state: "idle" } };
let connected = false;
let submitting = false;
let announcement = "";
let polling = false;
let timer;
const cards = new Map();
const t = (key, values = {}) => (tables[language][key] ?? tables.en[key] ?? key)
  .replace(/\{(\w+)\}/g, (_, key) => values[key]);
const numeric = value => typeof value === "number" && Number.isFinite(value);
const number = value => numeric(value) ? new Intl.NumberFormat(language, { maximumFractionDigits: 1 }).format(value) : "·";
const duration = value => numeric(value) ? t("meta.elapsed", { n: (Math.max(0, value) / 1000).toFixed(1) }) : "·";
const busy = () => ["running", "reviewing"].includes(current.state);

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

for (const [index, role] of roles.entries()) {
  const card = element("article", "agent-card");
  card.dataset.role = role;
  const header = element("div", "agent-head");
  const icon = element("span", "role-icon", ["K8s", "M", "L"][index]);
  icon.setAttribute("aria-hidden", "true");
  const title = element("div");
  const heading = element("h3");
  const source = element("p", "agent-source");
  title.append(heading, source);
  const chip = element("span", "status-chip");
  header.append(icon, title, chip);
  const report = element("p", "agent-report");
  const evidence = element("div", "evidence-block");
  const meta = element("div", "agent-meta");
  const calls = element("span"), tools = element("span"), elapsed = element("span");
  meta.append(calls, tools, elapsed);
  card.append(header, report, evidence, meta);
  $("agents").append(card);
  cards.set(role, { card, heading, source, chip, report, evidence, calls, tools, elapsed, evidenceSignature: null });
}

function fact(list, key, value, values) {
  const row = element("div");
  row.append(element("dt", "", t(key, values)), element("dd", "", value));
  list.append(row);
}

function renderEvidence(view, role, evidence) {
  const signature = language + JSON.stringify(evidence);
  if (view.evidenceSignature === signature) return;
  view.evidenceSignature = signature;
  const opened = view.evidence.querySelector("details")?.open ?? false;
  view.evidence.replaceChildren(element("h4", "", t("evidence.title")));
  if (!evidence || typeof evidence !== "object") {
    view.evidence.append(element("p", "evidence-empty", t("evidence.empty")));
    return;
  }
  const list = element("dl", "fact-list");
  if (role === "kubernetes") {
    const deployments = Array.isArray(evidence.deployments) ? evidence.deployments : [];
    for (const item of deployments) {
      if (!["inventory", "orders"].includes(item.name)) continue;
      fact(list, "evidence.ready", `${number(item.ready)} / ${number(item.desired)}`, { name: item.name });
    }
    const inventory = deployments.find(item => item.name === "inventory");
    if (inventory) fact(list, "evidence.probe", `${numeric(inventory.probe_port) ? inventory.probe_port : "·"} / ${numeric(inventory.container_port) ? inventory.container_port : "·"}`);
    fact(list, "evidence.endpoints", number(evidence.inventory_service?.ready_endpoints));
  } else if (role === "metrics") {
    fact(list, "evidence.window", `${number(evidence.window_seconds)}s`);
    fact(list, "evidence.requests", number(evidence.total_requests));
    fact(list, "evidence.errors", number(evidence.requests_by_status?.["503"]));
    fact(list, "evidence.ratio", numeric(evidence.error_ratio) ? new Intl.NumberFormat(language, { style: "percent", maximumFractionDigits: 1 }).format(evidence.error_ratio) : "·");
  } else {
    const entries = Array.isArray(evidence.entries) ? evidence.entries : [];
    fact(list, "evidence.entries", number(evidence.count));
    fact(list, "evidence.log_errors", number(entries.filter(entry => entry.status === 503).length));
    fact(list, "evidence.dependency", number(entries.filter(entry => entry.error === "inventory_unavailable").length));
  }
  view.evidence.append(list);
  const details = element("details", "evidence-raw");
  details.open = opened;
  details.append(element("summary", "", t("evidence.raw")), element("pre", "", JSON.stringify(evidence, null, 2)));
  view.evidence.append(details);
}

function render() {
  document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
  document.title = t("page.title");
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
  for (const node of document.querySelectorAll("[data-i18n-aria]")) node.setAttribute("aria-label", t(node.dataset.i18nAria));
  for (const node of document.querySelectorAll("[data-lang]")) node.classList.toggle("on", node.dataset.lang === language);
  $("lang").setAttribute("aria-label", t("lang.label"));
  $("diagnose").disabled = !connected || busy() || submitting;
  $("diagnose").querySelector("[data-i18n]").textContent = t(busy() || submitting ? "action.running" : current.run_id ? "action.again" : "action.run");
  $("run-dot").dataset.state = current.state;
  $("run-label").textContent = t(`state.${current.state}`);
  $("connection").textContent = connected ? "" : t("error.connection");
  $("elapsed").textContent = current.run_id ? duration(current.elapsed_ms) : "";
  const totalCalls = (current.agents ?? []).reduce((sum, agent) => sum + (numeric(agent.model_calls) ? agent.model_calls : 0), 0) + (current.review?.model_calls ?? 0);
  $("calls").textContent = current.run_id ? t("meta.total_calls", { n: number(totalCalls) }) : "";
  const errorKey = announcement || (current.state === "failed" ? "error.run" : "");
  $("error").hidden = !errorKey;
  $("error").textContent = errorKey ? t(errorKey) : "";
  for (const role of roles) {
    const agent = current.agents?.find(agent => agent.role === role) ?? { role, state: "idle" };
    const state = ["idle", "running", "done", "failed"].includes(agent.state) ? agent.state : "idle";
    const view = cards.get(role);
    view.heading.textContent = t(`role.${role}`);
    view.source.textContent = t(`source.${role}`);
    view.chip.dataset.state = state;
    view.chip.textContent = t(`role.${state}`);
    view.report.textContent = agent.summary || t(state === "running" ? "report.running" : state === "failed" ? "report.failed" : `scope.${role}`);
    view.report.dataset.empty = String(!agent.summary);
    view.calls.textContent = t("meta.calls", { n: number(agent.model_calls ?? 0) });
    view.tools.textContent = t("meta.tools", { n: number(agent.tool_calls ?? 0) });
    view.elapsed.textContent = state === "idle" ? "·" : duration(agent.elapsed_ms);
    renderEvidence(view, role, agent.evidence);
  }
  const review = current.review ?? { state: "idle" };
  $("review-status").textContent = t(`role.${review.state}`);
  $("review-status").dataset.state = review.state;
  $("review-empty").hidden = Boolean(review.summary);
  $("review-empty").textContent = t(review.state === "running" ? "review.running" : "review.empty");
  $("review-summary").hidden = !review.summary;
  $("review-summary").textContent = review.summary || "";
  $("review-time").textContent = review.state === "idle" ? "" : duration(review.elapsed_ms);
  $("verification").dataset.verified = String(current.verified === true);
  $("verification").textContent = t(current.verified ? "review.verified" : current.state === "done" ? "review.unverified" : "review.pending");
}

function accept(data) {
  if (!data || !["idle", "running", "reviewing", "done", "failed"].includes(data.state) || !Array.isArray(data.agents)) throw Error("Invalid state");
  current = data;
  connected = true;
  render();
}

async function poll() {
  if (polling) return;
  polling = true;
  clearTimeout(timer);
  try {
    const response = await fetch("state", { cache: "no-store" });
    if (!response.ok) throw Error("State unavailable");
    accept(await response.json());
  } catch {
    connected = false;
    render();
  } finally {
    polling = false;
    timer = setTimeout(poll, document.hidden ? 4000 : busy() ? 500 : 1800);
  }
}

$("diagnose").addEventListener("click", async () => {
  if (busy() || submitting) return;
  submitting = true;
  announcement = "";
  render();
  try {
    const response = await fetch("diagnose", { method: "POST", headers: { "Content-Type": "application/json", "X-SRE-Console": "1" }, body: JSON.stringify({ language }) });
    if (response.status === 409) {
      announcement = "error.busy";
      await poll();
    } else {
      if (!response.ok) throw Error("Start failed");
      accept(await response.json());
    }
  } catch {
    announcement = "error.start";
  } finally {
    submitting = false;
    render();
    poll();
  }
});

$("lang").addEventListener("click", () => {
  language = language === "en" ? "zh" : "en";
  try { localStorage.setItem("ail-lang", language); } catch { /* Keep this page's choice. */ }
  render();
});
window.addEventListener("storage", event => {
  if (event.key !== "ail-lang" && event.key !== null) return;
  try { language = localStorage.getItem("ail-lang") === "zh" ? "zh" : "en"; } catch { return; }
  render();
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
render();
poll();
