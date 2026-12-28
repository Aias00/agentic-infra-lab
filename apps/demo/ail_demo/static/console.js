// The presenter's console. One page: the photo, the theme, the job as the back end runs it,
// the timeline, and the two guardrail controls of Act 3.
//
// What moves on this page is what the application reports: the steps and the notes come
// with every state it publishes (ail_demo/pipeline.py), the timeline's rows from
// /api/trace. The page adds two things it measures itself and says so: the seconds a step
// has been under way, counted from the job's own clock, and the answers to the burst.
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const node = document.createElement(tag); if (cls) node.className = cls; if (text != null) node.textContent = text; return node; };
const seconds = (ms) => `${(Math.max(0, ms) / 1000).toFixed(1)} s`;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const MAX_SIDE = 1536;

// -- the page's texts ----------------------------------------------------------------------
// Every sentence is in /static/strings.en.json and strings.zh.json, one table per language
// with the same keys. The application sends messages, not sentences (ail_demo/i18n.py):
// { k: key, v: values } or { raw: text shown as it is }. The page fills them in at every
// drawing, so switching the language changes every text at once and touches nothing else.
import {changes, lang, setLang, tables as STR} from "/static/locale.js";
import {imageEvidence, sandboxBackend, modelGateway, agentHarness} from "/static/topology-data.mjs";
import {mountTopology} from "/static/topology.js";
import {renderModelUsage} from "/static/model-usage.js";
const K = (key) => key;                       // marks a key that is kept in a table before it is used
const M = (k, v) => ({ k, v });               // a message kept for later, so that it follows the language
function show(value) {
  if (value == null) return "";
  if (Array.isArray(value)) {
    const parts = value.map(show);
    if (value.some((item) => item && typeof item === "object")) return parts.join(t("list.clause"));
    return parts.length > 1 ? parts.slice(0, -1).join(t("list.sep")) + t("list.last") + parts.at(-1) : parts.join("");
  }
  return typeof value === "object" ? tr(value) : String(value);
}
function t(key, values) {
  const sentence = STR[lang][key] ?? STR.en[key];
  if (sentence == null) { console.error(`no text for "${key}"`); return key; }
  return sentence.replace(/\{(\w+)\}/g, (_, name) => show(values?.[name]));
}
const tr = (message) => {
  if (server?.model_gateway === "hiroute" && message?.k === "tl.who.model")
    return modelGateway(server.model_gateway, server.harness).request;
  if (server?.sandbox_backend === "agent-sandbox" && ["who.sandbox", "tl.who.opensandbox"].includes(message?.k))
    return sandboxBackend(server.sandbox_backend).name + (message.k === "who.sandbox" ? " · gVisor" : "");
  return message == null ? "" : typeof message === "string" ? message : "raw" in message ? message.raw : t(message.k, message.v);
};
// What the application said went wrong: its own sentence for it when the page has one, else its words.
const reason = (body, status) => (body.code && body.code in STR.en ? M(body.code) : { raw: body.error || `HTTP ${status}` });
const updateTopology = mountTopology("image", t);
function applyStatic() {
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  document.title = t("title");
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
  for (const node of document.querySelectorAll("[data-i18n-title]")) node.title = t(node.dataset.i18nTitle);
  for (const node of document.querySelectorAll("[data-i18n-aria]")) node.setAttribute("aria-label", t(node.dataset.i18nAria));
  for (const node of document.querySelectorAll("[data-i18n-alt]")) node.alt = t(node.dataset.i18nAlt);
  for (const node of document.querySelectorAll("#lang [data-lang]")) node.classList.toggle("on", node.dataset.lang === lang);
}
changes.addEventListener("change", () => { applyStatic(); render(); });

let server = null;                    // the application's latest state
const ui = {
  photo: null,                        // { blob, url, width, height, from }: the still that Start uploads
  theme: null,
  uploading: null,                    // { began, bytes } while the upload is under way
  uploaded: {},                       // job id -> milliseconds this page measured from Start to accepted
  hiddenJob: undefined,               // the job that was on the page when a new photo was begun: no longer shown
  camera: { state: "off", message: null, stream: null, deviceId: localStorage.getItem("ail-camera") || "" },
  startError: null, photoError: null, drillError: null,
  subject: "job",                     // which timeline is shown: job, burst or drill
  burst: null, drillSeen: null, purgeArmed: 0, locked: false, live: false,
};
const clock = { id: null, from: 0, seen: null };
const traces = { job: null, drill: null };   // what /api/trace last answered, by subject

// -- the application's state: one WebSocket, and plain HTTP while it is down -------------------
function connect() {
  let delay = 500;
  const poll = async () => {
    try {
      const reply = await fetch("/api/state", { cache: "no-store" });
      if (reply.status === 403) { ui.locked = true; render(); return; }
      if (reply.ok) { if (ui.locked) location.reload(); accept(await reply.json()); }
    } catch { /* the next round */ }
  };
  poll();
  setInterval(() => { if (!ui.live) poll(); }, 2000);
  const open = () => {
    const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    socket.onopen = () => { delay = 500; ui.live = true; render(); };
    socket.onmessage = (event) => accept(JSON.parse(event.data));
    socket.onclose = () => { ui.live = false; render(); setTimeout(open, delay); delay = Math.min(delay * 2, 5000); };
  };
  open();
}
function accept(next) {
  const before = server;
  server = next;
  if (ui.hiddenJob === undefined) ui.hiddenJob = null;
  // The theme chosen last time in this browser, if it still exists; else the first one, which is the show's.
  if (ui.theme === null) ui.theme = (next.themes.find((item) => item.id === localStorage.getItem("ail-theme")) ?? next.themes[0])?.id ?? null;
  const job = shownJob();
  if (job && job.id !== before?.job?.id) { ui.subject = "job"; traces.job = null; }
  if (next.drill && next.drill.trace_id !== ui.drillSeen) { ui.drillSeen = next.drill.trace_id; if (before) ui.subject = "drill"; traces.drill = null; }
  render();
  refreshTrace();
}
// The job the page shows: the application's latest, unless a new photo was begun since.
const shownJob = () => (server?.job && server.job.id !== ui.hiddenJob ? server.job : null);
const busy = () => Boolean(ui.uploading || server?.busy);

// -- the photo: the camera, a file, or the test card -------------------------------------------
const cameraPossible = () => window.isSecureContext && Boolean(navigator.mediaDevices?.getUserMedia);
function stopCamera() {
  for (const track of ui.camera.stream?.getTracks() ?? []) track.stop();
  ui.camera.stream = null; $("video").srcObject = null;
  if (ui.camera.state === "live" || ui.camera.state === "starting") ui.camera.state = "off";
}
async function startCamera(deviceId) {
  const camera = ui.camera;
  if (!cameraPossible()) {
    camera.state = "unavailable";
    beginNewPhoto();
    camera.message = M("cam.msg.insecure", { origin: `${location.protocol}//${location.host}` });
    return render();
  }
  stopCamera();
  camera.state = "starting"; camera.message = null; ui.photoError = null; beginNewPhoto(); render();
  try {
    const video = { width: { ideal: 1920 }, height: { ideal: 1440 } };
    if (deviceId) video.deviceId = { exact: deviceId };
    camera.stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
  } catch (problem) {
    if (deviceId && ["OverconstrainedError", "NotFoundError"].includes(problem.name)) {
      camera.deviceId = ""; localStorage.removeItem("ail-camera");
      return startCamera("");                // the camera chosen last time is not there: any camera
    }
    camera.state = { NotAllowedError: "denied", SecurityError: "denied", NotFoundError: "none" }[problem.name] ?? "error";
    camera.message = { denied: M("cam.msg.denied"), none: M("cam.msg.none"), error: M("cam.msg.error", { name: problem.name }) }[camera.state];
    return render();
  }
  const video = $("video");
  video.srcObject = camera.stream;
  try { await video.play(); } catch { /* shown once it can play */ }
  const track = camera.stream.getVideoTracks()[0];
  camera.state = "live";
  camera.deviceId = track.getSettings().deviceId || deviceId || "";
  if (camera.deviceId) localStorage.setItem("ail-camera", camera.deviceId);
  track.onended = () => { if (camera.stream?.getVideoTracks()[0] === track) { stopCamera(); camera.state = "error"; camera.message = M("cam.msg.gone"); render(); } };
  await listCameras();
  render();
}
async function listCameras() {
  if (!navigator.mediaDevices?.enumerateDevices) return;
  const cameras = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput" && d.deviceId);
  const list = $("camera-list");
  if (!cameras.length) return;
  list.replaceChildren(...cameras.map((device, n) => {
    const option = el("option", null, device.label || t("cam.option", { n: n + 1 })); option.value = device.deviceId;
    option.selected = device.deviceId === ui.camera.deviceId; return option;
  }));
}
// A new photo is being made: the job that was on the page gives way to it.
function beginNewPhoto() { ui.hiddenJob = server?.job?.id ?? null; ui.startError = null; traces.job = null; }
function setPhoto(blob, width, height, from) {
  if (ui.photo) URL.revokeObjectURL(ui.photo.url);
  ui.photo = { blob, url: URL.createObjectURL(blob), width, height, from };
  ui.photoError = blob.size > (server?.max_upload_bytes ?? Infinity) ? M("photo.err.large") : null;
  beginNewPhoto(); render();
}
function clearPhoto() { if (ui.photo) URL.revokeObjectURL(ui.photo.url); ui.photo = null; }
// Scale to at most 1536 px and re-encode: a smaller upload, and no EXIF (no GPS position).
async function toJpeg(source, width, height) {
  const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
  const canvas = el("canvas"); canvas.width = Math.round(width * scale); canvas.height = Math.round(height * scale);
  canvas.getContext("2d").drawImage(source, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
  return { blob, width: canvas.width, height: canvas.height };
}
async function capture() {
  const video = $("video");
  if (ui.camera.state !== "live" || !video.videoWidth) return;
  const still = await toJpeg(video, video.videoWidth, video.videoHeight);
  setPhoto(still.blob, still.width, still.height, "camera");
}
async function useFile(file) {
  if (!file || busy()) return;
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const still = await toJpeg(bitmap, bitmap.width, bitmap.height);
    setPhoto(still.blob, still.width, still.height, "file");
  } catch {
    ui.photoError = M("photo.err.unreadable", { name: file.name }); render();
  }
}
async function useTestcard() {
  if (busy()) return;
  const reply = await fetch("/static/testcard.jpg");
  if (!reply.ok) { ui.photoError = M("photo.err.testcard"); return render(); }
  const blob = await reply.blob(); const bitmap = await createImageBitmap(blob);
  setPhoto(blob, bitmap.width, bitmap.height, "testcard");
}
function cameraButton() {
  if (busy()) return;
  if (ui.camera.state === "live" && !ui.photo) return capture();
  if (ui.camera.state === "live") { clearPhoto(); beginNewPhoto(); return render(); }   // retake: the camera is still on
  clearPhoto(); return startCamera(ui.camera.deviceId);
}

// -- Start: the photo and the theme in one request ---------------------------------------------
// What stands in the way of Start, as a message; nothing when it can go.
const startBlock = () => (ui.uploading ? M("block.uploading") : server?.busy ? M("block.busy")
  : !ui.photo ? M("block.photo") : ui.photoError ? M("block.photo_bad")
  : !ui.theme ? M("block.theme") : null);
async function start() {
  if (startBlock() || !server) return;
  ui.uploading = { began: performance.now(), bytes: ui.photo.blob.size }; ui.startError = null; ui.subject = "job";
  stopCamera(); render();
  const form = new FormData(); form.append("theme", ui.theme); form.append("photo", ui.photo.blob, "photo.jpg");
  try {
    const reply = await fetch("/api/jobs", { method: "POST", body: form });
    if (reply.ok) {
      ui.uploaded[(await reply.json()).id] = performance.now() - ui.uploading.began;
      ui.hiddenJob = null;
    } else {
      const body = await reply.json().catch(() => ({}));
      ui.startError = reply.status === 429 && !body.error ? M("start.err.limit") : reply.status === 403 ? M("start.err.token")
        : M("start.err.why", { why: reason(body, reply.status) });
    }
  } catch {
    ui.startError = M("start.err.silent");
  }
  ui.uploading = null; render();
}

// -- Act 3 (a): a burst at the gateway's rate limit --------------------------------------------
const counters = async () => { try { const r = await fetch("/api/guardrails", { cache: "no-store" }); return r.ok ? await r.json() : null; } catch { return null; } };
async function burst() {
  if (ui.burst?.running || !server) return;
  const total = 200;
  const run = ui.burst = { running: true, total, passed: 0, rejected: 0, other: 0, answers: [], refusal: null, began: 0, ms: null, before: null, after: null };
  ui.subject = "burst"; $("trace-details").open = true; render();
  run.before = await counters();
  run.began = performance.now();
  await Promise.all(Array.from({ length: total }, async () => {
    try {
      const reply = await fetch("/api/tap", { method: "POST", cache: "no-store" });
      const at = performance.now() - run.began;
      if (reply.status === 429) {
        run.rejected += 1; run.answers.push({ at, ok: false });
        if (!run.refusal) {
          const head = ["retry-after", "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset"].filter((h) => reply.headers.get(h) != null).map((h) => `${h}: ${reply.headers.get(h)}`);
          run.refusal = { status: `HTTP 429 ${reply.statusText}`.trim(), head, body: (await reply.text()).slice(0, 160).trim() };
        }
      } else if (reply.ok) { run.passed += 1; run.answers.push({ at, ok: true }); } else run.other += 1;
    } catch { run.other += 1; }
    paintSoon();
  }));
  run.ms = performance.now() - run.began; run.running = false; render();
  // The gateway's own counters reach Prometheus with its next scrape (every 5 s).
  for (let round = 0; round < 8 && ui.burst === run; round += 1) {
    await sleep(2000);
    run.after = await counters();
    render();
    const moved = (key) => run.before?.[key] != null && run.after?.[key] != null && run.after[key] - run.before[key];
    if (moved("tap_passed") + moved("tap_limited") >= run.passed + run.rejected) break;
  }
  run.settled = true; render();
}
async function drill() {
  if (server?.drill?.status === "running" || ui.drillAsked) return;
  ui.drillAsked = true; ui.drillError = null; $("trace-details").open = true; render();
  try {
    const reply = await fetch("/api/control/drill", { method: "POST" });
    if (!reply.ok) ui.drillError = M("start.err.why", { why: reason(await reply.json().catch(() => ({})), reply.status) });
  } catch { ui.drillError = M("drill.err.silent"); }
  ui.drillAsked = false; render();
}
async function purge() {
  if (busy()) return;
  if (Date.now() - ui.purgeArmed > 4000) { ui.purgeArmed = Date.now(); render(); setTimeout(render, 4100); return; }
  ui.purgeArmed = 0;
  await fetch("/api/control/purge", { method: "POST" });
  clearPhoto(); ui.hiddenJob = null; render();
}

// -- the timeline's rows, from the application -------------------------------------------------
let traceBusy = false;
async function refreshTrace() {
  const subject = ui.subject === "drill" ? "drill" : "job";
  const target = subject === "drill" ? server?.drill : shownJob();
  if (!target || traceBusy || (subject === "job" && target.status === "queued")) return;
  const known = traces[subject];
  const running = target.status === "running" || Boolean(known?.id === target.trace_id && known.data.running);
  // Asked again while it runs, and afterwards until the same trace came twice: spans reach
  // Jaeger a little after the job ends. The application's own timings do not change once it has ended.
  if (known && known.id === target.trace_id && !running && known.status === target.status && known.settled) return;
  traceBusy = true;
  try {
    const reply = await fetch(`/api/trace/${target.trace_id}`, { cache: "no-store" });
    if (reply.ok) {
      const data = await reply.json();
      const same = known && known.id === target.trace_id && known.status === target.status && known.data.rows.length === data.rows.length && known.data.source === data.source;
      const tracing = server.simulation ? server.simulation.tracing : server.tracing;
      const rounds = same ? (known.rounds ?? 0) + 1 : 0;
      traces[subject] = { id: target.trace_id, status: target.status, data, at: performance.now(), rounds,
        // The gateway's spans reach Jaeger some seconds after the application's: a trace counts as whole
        // only when it has not changed for 12 answers in a row.
        settled: !running && (data.source === "trace" ? rounds >= 12 : !tracing || rounds >= 12) };
      render();
    }
  } catch { /* the next round */ }
  traceBusy = false;
}
setInterval(refreshTrace, 1000);

// -- drawing ---------------------------------------------------------------------------------
let soon = 0;
const paintSoon = () => { if (!soon) soon = requestAnimationFrame(() => { soon = 0; render(); }); };
function control(button, { label, disabled = false, busy: working = false, pressed = null }) {
  const text = button.querySelector(".label") ?? button;
  if (label != null && text.textContent !== label) text.textContent = label;
  button.disabled = disabled || working;
  if (working) button.setAttribute("aria-busy", "true"); else button.removeAttribute("aria-busy");
  if (pressed != null) button.setAttribute("aria-pressed", String(pressed));
}
function hint(node, message, tone = "") {
  const text = tr(message);
  if (node.textContent !== text) { node.textContent = text; node.title = text; }
  for (const name of ["ok", "warn", "bad"]) node.classList.toggle(name, name === tone);
}
function elapsed(job) {
  // The job's clock follows the application's own count of how long it has run, so a page opened in the middle is right too.
  if (job.status === "running" && job.running_ms != null && (clock.id !== job.id || clock.seen !== job.running_ms))
    Object.assign(clock, { id: job.id, from: performance.now() - job.running_ms, seen: job.running_ms });
  return clock.id === job.id ? performance.now() - clock.from : 0;
}

function render() {
  $("locked").hidden = !ui.locked;
  if (!server) return;
  const job = shownJob();
  const now = job ? elapsed(job) : 0;
  updateTopology({...imageEvidence(job, traces.job, server.model_gateway), model_gateway: server.model_gateway, sandbox_backend: server.sandbox_backend, harness: server.harness, simulated: Boolean(server.simulation)}, lang);
  renderTop(job, now); renderPipeline(job, now); renderPictures(job, now); renderControls(job); renderGuardrails(); renderTimeline(job);
  $("sandbox-backend").textContent = server.simulation ? t("presenter.simulation") :
    `${agentHarness(server.harness)} · ${t("rollout.sandbox")} · ${sandboxBackend(server.sandbox_backend).name} · gVisor` +
    (server.model_gateway === "hiroute" ? " · HiRoute" : "");
  renderModelUsage($("model-usage"), job?.model_usage, t, lang, Boolean(server.simulation));
}

function badge(node, text, tone) { node.textContent = text; node.className = `badge ${tone}`.trim(); }
function renderTop(job, now) {
  const { backend, simulation: sim } = server;
  const mode = $("image-mode");
  mode.hidden = !sim && backend.mode !== "stub";
  mode.textContent = sim ? t("presenter.simulation") : mode.hidden ? "" : t("presenter.stub");
  if (sim) badge($("b-backend"), t("badge.sim"), "warn");
  else if (backend.mode === "stub") badge($("b-backend"), t("badge.stub"), "warn");
  else badge($("b-backend"), backend.mode === "reimagine" ? t("badge.image.reimagined", { name: backend.name }) : backend.race > 1 ? t("badge.image.raced", { name: backend.name, n: backend.race }) : t("badge.image", { name: backend.name }), "ok");
  if (server.busy) badge($("b-ready"), t("badge.busy"), "");
  else if (!server.warm) badge($("b-ready"), t("badge.cold"), "warn");
  else badge($("b-ready"), server.prepared ? t("badge.ready") : t("badge.warming"), server.prepared ? "ok" : "warn");
  const tracing = sim ? sim.tracing : server.tracing;
  badge($("b-trace"), tracing ? t("badge.tracing.on") : t("badge.tracing.off"), tracing ? "ok" : "");
  badge($("b-link"), ui.live ? t("badge.live") : t("badge.reconnecting"), ui.live ? "ok" : "bad");
  $("sim").hidden = !sim;
  if (sim) {
    const fill = (select, entries, chosen) => {
      if (!select.options.length) select.replaceChildren(...Object.entries(entries).map(([value, says]) => { const o = el("option", null, value); o.value = value; o.title = says; return o; }));
      if (document.activeElement !== select) select.value = chosen;
    };
    fill($("sim-scenario"), sim.scenarios, sim.scenario); fill($("sim-drill"), sim.drills, sim.drill);
    if (document.activeElement !== $("sim-speed")) $("sim-speed").value = String(sim.speed);
    $("sim-tracing").checked = sim.tracing;
  }
  const dial = $("clock");
  let text = "", tone = "";
  if (ui.uploading) { text = t("clock.uploading"); tone = "running"; }
  else if (job?.status === "queued") { text = t("clock.queued"); tone = "running"; }
  else if (job?.status === "running") { text = seconds(now); tone = "running"; }
  else if (job?.timings.picture != null) { text = seconds(job.timings.picture); tone = "done"; }
  else if (job?.status === "failed") { text = t("clock.failed"); tone = "failed"; }
  dial.hidden = !text;
  const unit = tone === "done" ? t("clock.unit") : "";
  if (dial.dataset.sign !== text + unit) { dial.dataset.sign = text + unit; dial.replaceChildren(document.createTextNode(text), ...(unit ? [el("small", null, unit)] : [])); }
  dial.className = `clock ${tone}`.trim();
}

const LANE = { used: K("lane.used"), picture: K("lane.picture"), cancelled: K("lane.cancelled"), refused: K("lane.refused"), dropped: K("lane.dropped"), failed: K("lane.failed"), running: K("lane.running") };
function renderPipeline(job, now) {
  const root = $("pipeline");
  let steps = job ? job.pipeline : server.pipeline;
  if (!job && ui.uploading) {
    steps = steps.map((s) => ({ ...s }));
    Object.assign(steps[0], { state: "active", text: M("step.upload.sending", { kb: Math.round(ui.uploading.bytes / 1024) }), since: null, page: performance.now() - ui.uploading.began });
  }
  if (root.children.length !== steps.length) {
    root.replaceChildren(...steps.map(() => {
      const card = el("article", "step pending");
      const foot = el("div", "foot"); foot.append(el("span", "mark"), el("span", "tag"), el("span", "time"));
      card.append(el("div", "title"), el("div", "text"), el("div", "lanes"), foot);
      return card;
    }));
  }
  steps.forEach((step, n) => {
    const card = root.children[n];
    const [title, text, lanes, foot] = card.children; const [mark, tag, time] = foot.children;
    const set = (node, value) => { if (node.textContent !== value) node.textContent = value; };
    card.className = `step ${step.state}${step.by === "application" ? " by-application" : ""}`;
    const said = tr(step.text);
    set(title, tr(step.title)); set(text, said);
    card.title = [tr(step.component), said].filter(Boolean).join("\n");
    text.hidden = !["active", "failed", "stopped"].includes(step.state);
    let when = "";
    if (step.state === "active") when = step.page != null ? seconds(step.page) : step.since != null ? seconds(now - step.since) : "";
    else if (step.state === "done") {
      const measured = step.id === "upload" && job ? ui.uploaded[job.id] : null;
      when = measured != null ? seconds(measured) : step.ms != null ? seconds(step.ms) : step.at != null ? t("time.at", { t: seconds(step.at) }) : "";
    } else if (step.state === "failed") when = t("time.failed");
    else if (step.state === "stopped") when = t("time.stopped");
    set(time, when);
    if (step.state === "active") { if (!mark.firstChild?.classList?.contains("spin")) mark.replaceChildren(el("span", "spin")); }
    else set(mark, { done: "✓", failed: "✕", stopped: "–" }[step.state] ?? "");
    set(tag, step.count > 1 ? `×${step.count}` : "");
    const requests = step.requests ?? [];
    lanes.hidden = !requests.length;
    if (lanes.children.length !== requests.length) lanes.replaceChildren(...requests.map(() => { const lane = el("div", "lane"); lane.append(el("span"), el("span", "what"), el("span")); return lane; }));
    requests.forEach((request, i) => {
      const lane = lanes.children[i];
      lane.className = `lane ${request.outcome}`;
      set(lane.children[0], String(request.n)); set(lane.children[1], LANE[request.outcome] ? t(LANE[request.outcome]) : request.outcome);
      set(lane.children[2], request.ms != null ? seconds(request.ms) : step.state === "active" ? seconds(now - step.since) : "");
    });
    text.style.webkitLineClamp = requests.length > 1 ? "1" : "";
  });
}

const CAPTION = { edit: K("result.caption.edit"), reimagine: K("result.caption.reimagine"), stub: K("result.caption.stub") };
const FROM = { camera: K("from.camera"), file: K("from.file"), testcard: K("from.testcard") };
const CAMERA_HEAD = { starting: K("cam.head.starting"), denied: K("cam.head.denied"), none: K("cam.head.none"), error: K("cam.head.error"), unavailable: K("cam.head.unavailable") };
const STAGE = { sandbox: K("stage.sandbox"), agent: K("stage.agent"), collect: K("stage.collect") };
function renderPictures(job, now) {
  const video = $("video"), photo = $("photo"), empty = $("photo-empty"), camera = ui.camera;
  let picture = null, caption = "";
  const liveNow = camera.state === "live" && !ui.photo && !job;
  if (job?.source) { picture = job.source; caption = t("caption.normalised"); }
  else if (ui.photo) {
    picture = ui.photo.url;
    const from = t(FROM[ui.photo.from]);
    caption = job || ui.uploading ? t("caption.unchecked", { from }) : t("caption.local", { from, w: ui.photo.width, h: ui.photo.height, kb: Math.round(ui.photo.blob.size / 1024) });
  } else if (liveNow) caption = t("caption.live");
  else if (job) caption = t("caption.with_app");
  video.hidden = !liveNow;
  photo.hidden = !picture;
  if (picture && photo.getAttribute("src") !== picture) photo.src = picture;
  empty.hidden = Boolean(picture) || liveNow;
  if (!empty.hidden) {
    const tone = ["denied", "none", "error", "unavailable"].includes(camera.state) ? "warn" : "";
    const head = CAMERA_HEAD[camera.state] ? t(CAMERA_HEAD[camera.state]) : job ? "" : t("caption.none");
    const body = camera.message ? tr(camera.message) : job ? t("photo.empty.job") : t("photo.empty.idle");
    empty.className = `placeholder ${tone}`.trim();
    if (empty.firstChild?.textContent !== head || empty.lastChild?.textContent !== body) empty.replaceChildren(el("strong", null, head), document.createTextNode(body));
  }
  $("photo-caption").textContent = caption;

  const result = $("result"), waiting = $("result-empty");
  result.hidden = !job?.image;
  if (job?.image && result.getAttribute("src") !== job.image) result.src = job.image;
  waiting.hidden = Boolean(job?.image);
  const image = job?.pipeline.find((s) => s.id === "image");
  let head = "", body = t("result.empty"), tone = "";
  if (job?.status === "failed") { head = t("result.failed.head"); body = t("result.failed.body"); tone = "bad"; }
  else if (image?.state === "active") { head = t("result.working.head", { t: seconds(now - image.since) }); body = t("result.working.body"); }
  else if (job?.status === "running" || ui.uploading) body = t("result.running");
  waiting.className = `placeholder ${tone}`.trim();
  if (waiting.firstChild?.textContent !== head || waiting.lastChild?.textContent !== body) waiting.replaceChildren(el("strong", null, head), document.createTextNode(body));
  $("result-caption").textContent = !job?.image ? "\u00a0" : server.simulation ? t("result.caption.sim") : CAPTION[job.mode] ? t(CAPTION[job.mode]) : "";
  const failure = $("failure");
  failure.hidden = job?.status !== "failed";
  if (job?.status === "failed") {
    // Where it failed is the page's sentence; why is the application's or the provider's own words.
    const [stage, ...rest] = job.error.split(": ");
    failure.textContent = t("failure", { stage: STAGE[stage] ? t(STAGE[stage]) : stage, why: rest.join(": ") }); failure.title = failure.textContent;
  }
  // Put failures first, then warnings and other job notes.
  const rank = { bad: 0, warn: 1, info: 2 };
  const notes = [...(job?.notes ?? [])].sort((a, b) => rank[a.tone] - rank[b.tone]);
  const list = $("notes");
  if (list.children.length !== notes.length) list.replaceChildren(...notes.map(() => el("li")));
  notes.forEach((note, n) => { const item = list.children[n], said = tr(note.text); if (item.textContent !== said) { item.textContent = said; item.title = said; } item.className = note.tone; });
  const prompt = $("prompt");
  $("prompt-details").hidden = !job?.prompt;
  if (job?.prompt) {
    // The prompt is the model's own writing, and what the application added is what the image model was sent: neither is translated.
    const added = job.prompt_added ? t("prompt.added", { added: job.prompt_added }) : "";
    const whole = `${t("prompt.label")}“${job.prompt}”${t("prompt.end")}${added}`;
    if (prompt.title !== whole) { prompt.title = whole; prompt.replaceChildren(el("b", null, t("prompt.label")), document.createTextNode(`“${job.prompt}”${t("prompt.end")}${added}`)); }
  } else if (prompt.title) { prompt.title = ""; prompt.replaceChildren(); }
}

function renderControls(job) {
  const camera = ui.camera, working = busy();
  const label = camera.state === "starting" ? t("btn.camera.starting") : camera.state === "live" ? (ui.photo ? t("btn.retake") : t("btn.capture")) : ui.photo && ui.photo.from === "camera" ? t("btn.retake") : t("btn.camera");
  control($("camera"), { label, disabled: working, busy: camera.state === "starting" });
  control($("file"), { label: t("btn.file"), disabled: working });
  const cameras = $("camera-list");
  cameras.hidden = camera.state !== "live";
  cameras.disabled = working || cameras.hidden;
  if (cameras.options.length === 1 && !cameras.options[0].value && cameras.options[0].textContent !== t("cam.list.off")) cameras.options[0].textContent = t("cam.list.off");
  $("testcard").disabled = working;
  $("purge").disabled = working || !(server.job || server.has_stage_photo || ui.photo);
  $("purge").textContent = Date.now() - ui.purgeArmed < 4000 ? t("link.purge.armed") : t("link.purge");
  $("purge").className = `link${Date.now() - ui.purgeArmed < 4000 ? " armed" : ""}`;
  if (ui.photoError) hint($("photo-hint"), ui.photoError, "bad");
  else if (camera.message && !ui.photo) hint($("photo-hint"), M("hint.photo.nocamera"), "warn");   // why is in the left picture, whole
  else if (ui.photo && !job) hint($("photo-hint"), M("hint.photo.ready"), "ok");
  else if (camera.state === "live") hint($("photo-hint"), M("hint.photo.live"), "");
  else if (!cameraPossible()) hint($("photo-hint"), M("hint.photo.insecure"), "warn");
  else if (working) hint($("photo-hint"), M("hint.photo.job"), "");
  else if (ui.photo) hint($("photo-hint"), M("hint.photo.again"), "");
  else hint($("photo-hint"), job ? M("hint.photo.another") : null, "");

  // The themes' names are the page's (theme.<id> in the tables); one the tables do not know keeps its own label.
  const themes = $("themes");
  if (themes.children.length !== server.themes.length || themes.dataset.lang !== lang) {
    themes.dataset.lang = lang;
    themes.replaceChildren(...server.themes.map((theme, n) => {
      const button = el("button", "", `theme.${theme.id}` in STR.en ? t(`theme.${theme.id}`) : theme.label);
      button.type = "button"; button.dataset.theme = theme.id; button.title = theme.instruction;
      if (n < 9) button.setAttribute("aria-keyshortcuts", String(n + 1));
      button.onclick = () => chooseTheme(theme.id);
      return button;
    }));
  }
  for (const button of themes.children) { button.disabled = working; button.setAttribute("aria-pressed", String(button.dataset.theme === ui.theme)); }
  const blocked = startBlock();
  control($("start"), { label: ui.uploading ? t("btn.uploading") : server.busy ? t("btn.running") : t("btn.start"), disabled: Boolean(blocked) && !working, busy: working });
  if (ui.startError) hint($("start-hint"), ui.startError, "bad");
  else hint($("start-hint"), blocked, "");
}
function chooseTheme(id) { if (busy()) return; ui.theme = id; localStorage.setItem("ail-theme", id); render(); }

function renderGuardrails() {
  const run = ui.burst;
  control($("burst"), { label: run?.running ? t("btn.burst.sending") : t("btn.burst"), busy: Boolean(run?.running) });
  $("burst-passed").textContent = run ? run.passed : "–"; $("burst-rejected").textContent = run ? run.rejected : "–";
  $("burst-passed").closest(".counts").classList.toggle("idle", !run);
  const split = $("burst-split"); split.hidden = !run;
  if (run) { split.children[0].style.width = `${100 * run.passed / run.total}%`; split.children[1].style.width = `${100 * run.rejected / run.total}%`; }
  // The limit as the application was told it: its usual value has a sentence here, another is shown as it was set.
  if (!run) hint($("burst-hint"), M("burst.limit", { limit: server.tap_limit_default ? M("burst.limit.default") : server.tap_limit }), "");
  else if (run.running) hint($("burst-hint"), M("burst.progress", { done: run.passed + run.rejected + run.other, total: run.total }), "");
  else {
    // Until the gateway's counters have moved (its next scrape), the page says it is waiting, not "+0".
    const fresh = run.settled || (run.after && run.before && (run.after.tap_passed ?? 0) + (run.after.tap_limited ?? 0) > (run.before.tap_passed ?? 0) + (run.before.tap_limited ?? 0));
    const moved = (key) => (fresh && run.before?.[key] != null && run.after?.[key] != null ? `+${Math.round(run.after[key] - run.before[key])}` : null);
    const passed = moved("tap_passed"), limited = moved("tap_limited"), reached = run.after?.taps != null && run.before?.taps != null ? run.after.taps - run.before.taps : null;
    const own = passed == null ? (run.settled ? t("burst.gw.none") : t("burst.gw.waiting"))
      : reached != null ? t("burst.gw.count_reached", { passed, limited, reached }) : t("burst.gw.count", { passed, limited });
    // The status line and the header are the gateway's own, as received.
    const refusal = run.refusal ? t("burst.refusal", { what: [run.refusal.status, ...run.refusal.head.slice(0, 1)].join(" · ") })
      : run.other ? t("burst.none_silent", { n: run.other }) : t("burst.none");
    hint($("burst-hint"), [refusal, own, ...(run.other && run.refusal ? [t("burst.silent", { n: run.other })] : [])].join(t("sentence.sep")), run.refusal ? "" : "warn");
  }

  const state = server.drill, verdict = $("drill-verdict");
  const running = state?.status === "running";
  control($("drill"), { label: running ? t("btn.running") : t("btn.drill"), busy: running || Boolean(ui.drillAsked) });
  const number = (value) => (value == null ? t("drill.nodata") : Math.round(value));
  const say = (text, tone) => { if (verdict.textContent !== text) verdict.textContent = text; verdict.className = `verdict ${tone}`; };
  if (!state) {
    say(t("verdict.idle"), "idle");
    hint($("drill-hint"), ui.drillError || M("drill.idle"), ui.drillError ? "bad" : "");
  } else {
    const received = server.drop_hits - state.receiver_before;
    const held = state.refused && state.direct_blocked && received === 0;
    if (running) say(t("verdict.trying"), "run");
    else if (state.status === "failed") say(t("verdict.failed"), "bad");
    else if (held) say(t("verdict.held"), "ok");
    else say(t("verdict.leak"), "bad");
    const counted = M("drill.counted", { before: number(state.denied_before), after: state.denied_after == null ? t("drill.waiting") : number(state.denied_after) });
    if (ui.drillError) hint($("drill-hint"), ui.drillError, "bad");
    else if (running) hint($("drill-hint"), M("drill.running"), "");
    else if (state.status === "failed") hint($("drill-hint"), M("drill.broken", { why: state.output ?? "" }), "bad");   // why: the application's own words
    else hint($("drill-hint"), held ? M("drill.held", { n: received, counted })
      : M("drill.leak", { proxy: state.refused ? M("drill.proxy.refused") : M("drill.proxy.passed"), direct: state.direct_blocked ? M("drill.direct.blocked") : M("drill.direct.open"), n: received }), held ? "" : "bad");
  }
}

// The time axis: a round number of seconds, in steps, so that bars do not creep while rows arrive.
function axisEnd(total, floor) {
  const want = Math.max(total, floor, 1);
  const step = [100, 200, 500, 1000, 2000, 5000, 10000, 20000, 30000, 60000].find((s) => want / s <= 6) ?? 120000;
  return { end: Math.ceil(want / step) * step, step };
}
function renderTimeline(job) {
  if (!$("trace-details").open) return;
  const subject = ui.subject;
  for (const tab of document.querySelectorAll(".tabs button")) tab.setAttribute("aria-selected", String(tab.dataset.subject === subject));
  const source = $("t-source"), raw = $("t-raw"), rowsNode = $("t-rows"), more = $("t-more");
  let rows = [], total = 0, floor = 0, text = "", real = null, rawText = "";
  const jaeger = $("jaeger-link");
  const jaegerTarget = subject === "drill" ? server.drill : job;
  const canOpenJaeger = Boolean(server.tracing && jaegerTarget?.trace_id && (subject === "job" || subject === "drill"));
  jaeger.hidden = !canOpenJaeger;
  if (canOpenJaeger) jaeger.href = `/jaeger/trace/${encodeURIComponent(jaegerTarget.trace_id)}`;
  if (subject === "burst") {
    const run = ui.burst;
    if (!run) text = t("tl.burst.none");
    else {
      total = run.ms ?? performance.now() - run.began; floor = 500; real = false;
      text = t("tl.burst.source", { t: seconds(total) });
      rows = [{ id: "burst-ok", depth: 1, kind: "hop", family: "gateway", component: M("tl.who.gateway_app"), label: M("tl.burst.passed", { n: run.passed }), mark: "", ticks: run.answers.filter((a) => a.ok), tail: String(run.passed) },
        { id: "burst-no", depth: 1, kind: "hop", family: "gateway", component: M("tl.who.gateway"), label: M("tl.burst.rejected", { n: run.rejected }), mark: "rate-limited", ticks: run.answers.filter((a) => !a.ok), tail: String(run.rejected) }];
      if (run.refusal) rawText = `${t("tl.burst.raw")}\n${[run.refusal.status, ...run.refusal.head].join("\n")}${run.refusal.body ? `\n\n${run.refusal.body}` : ""}`;
    }
  } else {
    const target = subject === "drill" ? server.drill : job;
    const known = traces[subject === "drill" ? "drill" : "job"];
    const data = known && target && known.id === target.trace_id ? known.data : null;
    if (!target) text = subject === "drill" ? t("tl.none.drill") : t("tl.none.job");
    else if (!data) text = target.status === "queued" ? t("tl.waiting") : t("tl.reading");
    else {
      rows = data.rows; real = data.source === "trace";
      const running = data.running;
      // A hop that is under way grows with the clock between two answers of the application.
      const drift = running ? performance.now() - known.at : 0;
      const marks = !running && subject === "job";     // the slow hop is named once the job has ended
      rows = rows.map((row) => ({ ...row, ms: row.live ? row.ms + drift : row.ms, slowest: marks && row.slowest, slow_part: marks && row.slow_part }));
      total = Math.max(0, ...rows.map((row) => row.start + row.ms));
      floor = running ? (subject === "drill" ? 10000 : 30000) : 0;
      text = t("tl.source", { what: subject === "drill" ? t("tl.what.drill") : running ? t("tl.what.job_running") : t("tl.what.job"), t: seconds(total), note: data.note });
      // The command as it was run, with the trace context it carried shortened.
      if (subject === "drill" && target.command) rawText = `$ ${target.command.replace(/\b00-[0-9a-f]{32}-[0-9a-f]{16}-01\b/, "<traceparent>")}\n${(target.output ?? t("tl.running")).replace(/\n{2,}/g, "\n")}`;
    }
  }
  source.replaceChildren(...(real == null ? [] : [el("b", real ? "real" : "own", real ? t("tl.tag.real") : t("tl.tag.own"))]), document.createTextNode(text)); source.title = text;
  const { end, step } = axisEnd(total, floor);
  const axis = $("t-axis");
  const ticks = rows.length ? Array.from({ length: Math.floor(end / step) + 1 }, (_, n) => n * step) : [];
  if (axis.children.length !== ticks.length) axis.replaceChildren(...ticks.map(() => el("i")));
  ticks.forEach((at, n) => { const tick = axis.children[n]; tick.style.left = `${100 * at / end}%`; const label = at === 0 ? "0" : end <= 1000 ? `${at} ms` : `${at / 1000} s`; if (tick.textContent !== label) tick.textContent = label; });
  // Rows are kept by id, so a row that was there stays where it is when others arrive.
  const have = new Map([...rowsNode.children].map((node) => [node.dataset.id, node]));
  const order = rows.map((row) => {
    let node = have.get(row.id);
    if (!node) {
      node = el("div", "t-row"); node.dataset.id = row.id;
      const label = el("div", "t-label"); label.append(el("span", "t-comp"), el("span", "t-text"), el("span", "t-detail"));
      const track = el("div", "t-track"); track.append(el("div", "t-bar"));
      node.append(label, track, el("div", "t-ms"));
    }
    have.delete(row.id);
    node.className = `t-row kind-${row.kind} c-${row.family ?? "demo"}${row.depth >= 3 ? " deep" : ""}${row.live ? " live" : ""}${row.instant ? " instant" : ""}${row.slowest ? " slowest" : ""}${row.slow_part ? " slowpart" : ""}${row.mark ? ` m-${row.mark}` : ""}`;
    node.style.setProperty("--depth", row.depth);
    const [label, track, ms] = node.children;
    const who = tr(row.component), what = tr(row.label), detail = row.detail ? ` · ${tr(row.detail)}` : "";
    if (label.children[0].textContent !== who) label.children[0].textContent = who;
    if (label.children[1].textContent !== what) label.children[1].textContent = what;
    if (label.children[2].textContent !== detail) label.children[2].textContent = detail;
    label.title = `${who}: ${what}${detail}`;
    const bar = track.children[0];
    if (row.ticks) {
      bar.hidden = true;
      while (track.children.length - 1 < row.ticks.length) track.append(el("i", `t-tick${row.mark ? " no" : ""}`));
      while (track.children.length - 1 > row.ticks.length) track.lastChild.remove();
      row.ticks.forEach((tick, n) => { track.children[n + 1].style.left = `${100 * tick.at / end}%`; });
      ms.textContent = row.tail;
    } else {
      bar.hidden = false;
      bar.style.left = `${100 * row.start / end}%`; bar.style.width = row.instant ? "" : `${Math.max(0.3, 100 * row.ms / end)}%`;
      const chips = [];
      // A status is the gateway's own number; the words are the page's.
      if (row.mark === "refused") chips.push(["no", row.status || t("chip.refused")]);
      if (row.mark === "rate-limited") chips.push(["no", "429"]);
      if (row.mark === "error") chips.push(["no", row.status || t("chip.failed")]);
      if (row.mark === "won") chips.push(["yes", t("chip.used")]);
      if (row.mark === "cancelled" || row.mark === "unused") chips.push(["off", row.mark === "cancelled" ? t("chip.cancelled") : t("chip.unused")]);
      if (row.slowest) chips.push(["slow", t("chip.slowest")]);
      const when = row.instant ? t("time.at", { t: seconds(row.start) }) : seconds(row.ms);
      const sign = `${when}|${chips.map((c) => c[1]).join()}`;
      if (ms.dataset.sign !== sign) { ms.dataset.sign = sign; ms.replaceChildren(document.createTextNode(when), ...chips.map(([tone, word]) => el("span", `chip ${tone}`, word))); }
      else if (ms.firstChild.nodeValue !== when) ms.firstChild.nodeValue = when;
    }
    return node;
  });
  for (const gone of have.values()) gone.remove();
  order.forEach((node, n) => { if (rowsNode.children[n] !== node) rowsNode.insertBefore(node, rowsNode.children[n] ?? null); });
  raw.hidden = !rawText; if (raw.textContent !== rawText) raw.textContent = rawText;
  // Rows that do not fit are not cut off silently. In the larger view the rows share the height.
  const grid = rowsNode.parentElement, rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const visible = [...rowsNode.children].filter((node) => node.offsetParent !== null).length;
  const room = (grid.clientHeight - 1.05 * rem) / rem;
  if ($("timeline").classList.contains("zoom")) rowsNode.style.setProperty("--row", `${Math.max(1.15, Math.min(1.72, room / Math.max(1, visible))).toFixed(3)}rem`);
  else rowsNode.style.removeProperty("--row");
  const shown = [...rowsNode.children].filter((node) => node.offsetParent !== null);
  const fit = shown.filter((node) => node.offsetTop + node.offsetHeight <= grid.clientHeight + 1).length;
  const hiddenDeep = rows.filter((row) => row.depth >= 3).length;
  const zoomed = $("timeline").classList.contains("zoom");
  const left = shown.length - fit;
  const says = left > 0 ? (zoomed ? (left > 1 ? t("tl.more.fit.many", { n: left }) : t("tl.more.fit.one")) : left > 1 ? t("tl.more.below.many", { n: left }) : t("tl.more.below.one"))
    : !zoomed && hiddenDeep ? (hiddenDeep > 1 ? t("tl.more.deep.many", { n: hiddenDeep }) : t("tl.more.deep.one")) : "";
  more.hidden = !says; if (more.textContent !== says) more.textContent = says;
}

// The clock, the seconds of the step under way and the bars of hops under way move between two states.
setInterval(() => { if (!server) return; const job = shownJob(); if (ui.uploading || job?.status === "running" || server.drill?.status === "running" || ui.burst?.running || traces.job?.data.running) render(); }, 100);

// -- wiring ----------------------------------------------------------------------------------
function zoom(id) {
  if (id === "timeline") $("trace-details").open = true;
  for (const panel of ["pictures", "timeline"]) $(panel).classList.toggle("zoom", panel === id && !$(panel).classList.contains("zoom"));
  render();
}
function flash(button) { button.classList.add("pressed"); setTimeout(() => button.classList.remove("pressed"), 160); }
function showGuard(run) {
  $("guard-controls").showPopover();
  run();
}
$("camera").onclick = cameraButton;
$("file").onclick = () => { if (!busy()) $("file-input").click(); };
$("file-input").onchange = (event) => { useFile(event.target.files[0]); event.target.value = ""; };
$("camera-list").onchange = (event) => { clearPhoto(); startCamera(event.target.value); };
$("testcard").onclick = useTestcard; $("purge").onclick = purge;
$("start").onclick = start; $("burst").onclick = burst; $("drill").onclick = drill;
$("lang").onclick = () => setLang(lang === "en" ? "zh" : "en");
$("zoom-pictures").onclick = () => zoom("pictures"); $("zoom-timeline").onclick = () => zoom("timeline");
$("trace-details").addEventListener("toggle", render);
for (const tab of document.querySelectorAll(".tabs button")) tab.onclick = () => { ui.subject = tab.dataset.subject; render(); refreshTrace(); };
navigator.mediaDevices?.addEventListener?.("devicechange", () => { if (ui.camera.state === "live") listCameras(); });

const frame = $("frame-photo");
let dragDepth = 0;
const dragging = (on) => { frame.classList.toggle("drag", on); $("dropmark").hidden = !on; };
window.addEventListener("dragenter", (event) => { if (event.dataTransfer?.types.includes("Files")) { dragDepth += 1; dragging(!busy()); } });
window.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) dragging(false); });
window.addEventListener("dragover", (event) => event.preventDefault());
window.addEventListener("drop", (event) => { event.preventDefault(); dragDepth = 0; dragging(false); useFile(event.dataTransfer?.files[0]); });

const KEYS = {
  c: () => [$("camera"), cameraButton], p: () => [$("file"), () => $("file").click()],
  b: () => [$("burst"), () => showGuard(burst)], d: () => [$("drill"), () => showGuard(drill)],
  f: () => [$("zoom-pictures"), () => zoom("pictures")], t: () => [$("zoom-timeline"), () => zoom("timeline")],
  enter: () => [$("start"), start], l: () => [$("lang"), () => setLang(lang === "en" ? "zh" : "en")],
};
document.addEventListener("keydown", (event) => {
  // A held key does not repeat an action, and keys typed into a field or with a modifier are not shortcuts.
  if (event.repeat || event.ctrlKey || event.metaKey || event.altKey || ui.locked || $("topology").open) return;
  const on = event.target.tagName;
  if (on === "SELECT" || on === "INPUT" || on === "TEXTAREA") return;
  const key = event.key.toLowerCase();
  if ($("console-more").matches(":popover-open") || ($("guard-controls").matches(":popover-open") && !["b", "d"].includes(key))) return;
  if (key === "escape") { for (const panel of ["pictures", "timeline"]) $(panel).classList.remove("zoom"); return render(); }
  if (key === "enter" && on === "BUTTON") return;      // Enter on a button presses that button
  const theme = server?.themes[Number(key) - 1];
  if (theme) { const button = $("themes").children[Number(key) - 1]; if (button && !button.disabled) { flash(button); chooseTheme(theme.id); } return; }
  const entry = KEYS[key]?.();
  if (!entry) return;
  event.preventDefault();
  const [button, act] = entry;
  if (button.disabled) return;
  flash(button); act();
});

// A button pressed with the mouse gives the keyboard back to the page, so that Enter means Start
// and not that button once more. A button reached with Tab keeps the focus.
document.addEventListener("click", (event) => { if (event.detail > 0) event.target.closest?.("button")?.blur(); });

const simulate = (body) => fetch("/api/sim", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
$("sim-scenario").onchange = (event) => simulate({ scenario: event.target.value });
$("sim-drill").onchange = (event) => simulate({ drill: event.target.value });
$("sim-speed").onchange = (event) => simulate({ speed: Number(event.target.value) });
$("sim-tracing").onchange = (event) => simulate({ tracing: event.target.checked });
$("sim").onsubmit = (event) => event.preventDefault();

applyStatic();
connect();
