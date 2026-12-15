import {sandboxBackend, modelGateway, agentHarness} from "./topology-data.mjs";

// Nodes describe the Local profile. Evidence from a run changes only the connection states.
const width = 1050;
const cardWidth = 176;
const cardHeight = 72;
const states = {
  configured: "topology.configured",
  attempted: "topology.attempted",
  observed: "topology.observed",
  failed: "topology.failed",
};

const browser = {id: "browser", label: "topology.browser", kind: "Client", x: 100, y: 206};
const gateway = {id: "gateway", name: "inference-gateway", ns: "inference", kind: "Gateway / Service", workload: "Agentgateway proxy Pod", x: 312, y: 206};
const app = {id: "app", name: "demo-app", ns: "demo", kind: "Service", workload: "Deployment/demo-app", x: 524, y: 206};
const model = {id: "model", name: "Model API", kind: "HTTP API", x: 524, y: 68};
const sandbox = {id: "sandbox", name: "gVisor sandbox", ns: "opensandbox", kind: "Pod"};
const opensandbox = {id: "opensandbox", name: "opensandbox-server", ns: "opensandbox-system", kind: "Service", workload: "OpenSandbox server Pod"};
const entry = {from: "browser", to: "gateway", id: "entry", call: "HTTP :8080"};
const ingress = {from: "gateway", to: "app", id: "entry", call: "HTTP → :8080"};
const inference = {from: "gateway", to: "model", id: "model", call: "POST /v1/chat/completions"};

const layouts = {
  image: {
    height: 394,
    nodes: [browser, gateway, app, model,
      {...opensandbox, x: 736, y: 206}, {...sandbox, x: 948, y: 206},
      {id: "mcp", name: "opensandbox-mcp", ns: "opensandbox-system", kind: "Service", workload: "Deployment/opensandbox-mcp", x: 736, y: 330},
      {id: "provider", label: "topology.provider", kind: "HTTPS", x: 736, y: 68}],
    links: [entry, ingress, inference,
      {from: "app", to: "gateway", id: "agent", call: "DeepSeek Harness · model / MCP", offset: 23},
      {from: "gateway", to: "app", id: "imageTool", call: "MCP edit_image → :8081", offset: -23},
      {from: "gateway", to: "mcp", id: "sandboxTool", call: "MCP sandbox_command_run", offset: 23},
      {from: "mcp", to: "opensandbox", id: "sandboxExec", call: "OpenSandbox server proxy"},
      {from: "app", to: "opensandbox", id: "provision", call: "OpenSandbox API"},
      {from: "opensandbox", to: "sandbox", id: "sandboxExec", call: "OpenSandbox executor"},
      {from: "app", to: "provider", id: "provider", call: "Image API"}],
  },
  release: {
    height: 500,
    nodes: [browser, gateway, app, model,
      {id: "console", name: "release-console", ns: "demo", kind: "Service", workload: "Deployment/release-console", x: 736, y: 206},
      {id: "checkout", name: "checkout", ns: "release-demo", kind: "Service", workload: "Deployment/checkout", x: 948, y: 206},
      {id: "reader", name: "release-reader", ns: "release-demo", kind: "Service", workload: "Deployment/release-reader", x: 524, y: 436},
      {id: "writer", name: "release-writer", ns: "release-demo", kind: "Service", workload: "Deployment/release-writer", x: 736, y: 327},
      {id: "checkoutPods", label: "topology.checkout_pods", ns: "release-demo", kind: "Pod", x: 948, y: 327},
      {id: "api", name: "Kubernetes API", kind: "Service", ns: "default", x: 736, y: 436},
      {...opensandbox, x: 948, y: 68}, {...sandbox, x: 736, y: 68}],
    links: [entry, ingress, inference,
      {from: "app", to: "console", id: "console", call: "HTTP /state · /actions"},
      {from: "console", to: "gateway", id: "agent", call: "DeepSeek Harness · model / MCP", via: 130},
      {from: "console", to: "gateway", id: "read", call: "MCP /release/mcp", via: 278},
      {from: "gateway", to: "reader", id: "read", call: "MCP /mcp"},
      {from: "reader", to: "api", id: "readApi", call: "GET · Deployment, Pods, Events, EndpointSlices"},
      {from: "console", to: "writer", id: "write", call: "POST /change", offset: 23},
      {from: "writer", to: "api", id: "writeApi", call: "PATCH Deployment/checkout"},
      {from: "console", to: "checkout", id: "checkout", call: "GET /ready"},
      {from: "checkout", to: "checkoutPods", id: "selector", call: "app=release-checkout · EndpointSlice"},
      {from: "console", to: "opensandbox", id: "provision", call: "OpenSandbox API", offset: -23},
      {from: "opensandbox", to: "sandbox", id: "sandboxExec", call: "OpenSandbox executor"}],
  },
};

function path(from, to, {offset = 0, via}) {
  if (via != null) {
    const top = via < from.y;
    const y = from.y + (top ? -1 : 1) * cardHeight / 2;
    const start = from.x - (top ? 18 : 0);
    const end = to.x + (top ? 0 : 18);
    return `M ${start} ${y} C ${start} ${via} ${start} ${via} ${start - 25} ${via}
      H ${end + 25} C ${end} ${via} ${end} ${via} ${end} ${y}`;
  }
  if (from.x === to.x) {
    const dy = Math.sign(to.y - from.y) * cardHeight / 2;
    return `M ${from.x} ${from.y + dy} V ${to.y - dy}`;
  }
  const dx = Math.sign(to.x - from.x) * cardWidth / 2;
  const x1 = from.x + dx;
  const x2 = to.x - dx;
  const mid = (x1 + x2) / 2;
  const y1 = from.y + offset;
  const y2 = to.y + (from.y === to.y ? offset : 0);
  return `M ${x1} ${y1} C ${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`;
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  node.className = className;
  if (value != null) node.textContent = value;
  return node;
}

function svg(tag, attributes) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
}

export function mountTopology(mode, t) {
  const trigger = document.getElementById("topology-open");
  const dialog = document.getElementById("topology");
  const baseLayout = layouts[mode];
  const layout = {height: baseLayout.height,
    nodes: baseLayout.nodes.map(node => ({...node})), links: baseLayout.links.map(link => ({...link}))};
  const nodes = new Map(layout.nodes.map(node => [node.id, node]));
  const name = node => node.name ?? t(node.label);
  const type = node => node.ns ? `${node.kind} · ${node.ns}` : node.kind;
  const scene = element("div", "topology-scene");
  scene.style.setProperty("--topology-ratio", `${width} / ${layout.height}`);
  const arrows = svg("svg", {viewBox: `0 0 ${width} ${layout.height}`, "aria-hidden": "true"});
  const defs = svg("defs", {});
  for (const state of Object.keys(states)) {
    const marker = svg("marker", {id: `topology-${state}`, viewBox: "0 0 9 9", refX: 8,
      refY: 4.5, markerWidth: 6, markerHeight: 6, orient: "auto", "data-state": state});
    marker.append(svg("path", {d: "M 0 0 L 9 4.5 L 0 9 Z"}));
    defs.append(marker);
  }
  arrows.append(defs);
  const paths = layout.links.map(link => {
    const arrow = svg("path", {d: path(nodes.get(link.from), nodes.get(link.to), link)});
    arrows.append(arrow);
    return arrow;
  });
  scene.append(arrows);

  let selected = mode === "release" ? "checkout" : "app";
  let evidence = {edges: {}};
  let signature;
  const details = dialog.querySelector(".topology-detail");
  const buttons = new Map();
  const legend = dialog.querySelector(".topology-legend");
  const scope = dialog.querySelector(".topology-scope");

  for (const node of layout.nodes) {
    const button = element("button", "topology-node");
    button.type = "button";
    button.dataset.node = node.id;
    button.style.left = `${node.x * 100 / width}%`;
    button.style.top = `${node.y * 100 / layout.height}%`;
    button.append(element("small", "", type(node)), element("strong", ""), element("span", "topology-meta"));
    button.addEventListener("click", () => { selected = node.id; paint(); });
    scene.append(button);
    buttons.set(node.id, button);
  }
  dialog.querySelector(".topology-scroll").append(scene);

  function note(node) {
    if (node.id === "checkout" && evidence.readyEndpoints != null) {
      return t("topology.endpoints", {count: evidence.readyEndpoints});
    }
    if (node.id === "sandbox" && evidence.sandbox) return t("topology.sandbox_assigned");
    if (node.id === "provider" && evidence.stub) return t("topology.stub");
    if (node.id === "checkoutPods" && evidence.pods?.length === 1) return evidence.pods[0].name;
    return node.workload ? "↓ " + node.workload : "";
  }

  function paint() {
    const backend = sandboxBackend(evidence.sandbox_backend);
    const alternate = evidence.sandbox_backend === "agent-sandbox";
    const modelRoute = modelGateway(evidence.model_gateway, evidence.harness);
    const harness = agentHarness(evidence.harness);
    for (const item of layout.nodes) {
      const original = baseLayout.nodes.find(node => node.id === item.id);
      Object.assign(item, original);
      if (item.id === "sandbox") item.ns = backend.namespace;
      if (item.id === "model" && modelRoute.direct) item.name = modelRoute.name;
      if (item.id === "opensandbox" && alternate) {
        Object.assign(item, {name: "SandboxClaim", ns: backend.namespace, kind: backend.resource,
          workload: "Agent Sandbox controller"});
      }
      buttons.get(item.id).querySelector("small").textContent = type(item);
    }
    for (const [index, link] of layout.links.entries()) {
      Object.assign(link, baseLayout.links[index]);
      if (modelRoute.direct && link.id === "model") {
        link.from = mode === "release" ? "console" : "app";
        link.call = "Model relay → HiRoute · POST /v1/chat/completions";
      }
      if (link.id === "agent") link.call = `${harness} · ${modelRoute.direct ? "MCP" : "model / MCP"}`;
      if (alternate && link.id === "provision") link.call = backend.provision;
      if (alternate && link.id === "sandboxExec") {
        link.call = backend.execute;
        if (link.from === "mcp") link.to = "sandbox";
        else link.from = mode === "release" ? "console" : "app";
      }
      paths[index].setAttribute("d", path(nodes.get(link.from), nodes.get(link.to), link));
    }
    scope.textContent = t(evidence.simulated ? "topology.simulated" : "topology.scope");
    legend.replaceChildren(...Object.entries(states).map(([state, key]) => {
      const item = element("span", "", t(key));
      item.dataset.state = state;
      return item;
    }));
    const node = nodes.get(selected);
    const related = layout.links.filter(edge => [edge.from, edge.to].includes(selected));
    const neighbors = new Set(related.flatMap(edge => [edge.from, edge.to]));
    for (const [i, edge] of layout.links.entries()) {
      const state = evidence.edges[edge.id] ?? "configured";
      paths[i].dataset.state = state;
      paths[i].dataset.related = related.includes(edge);
      paths[i].setAttribute("marker-end", `url(#topology-${state})`);
    }
    for (const [id, button] of buttons) {
      const item = nodes.get(id);
      button.querySelector("strong").textContent = name(item);
      button.querySelector(".topology-meta").textContent = note(item);
      button.setAttribute("aria-pressed", String(id === selected));
      button.dataset.related = neighbors.has(id);
      button.dataset.unready = ["checkout", "checkoutPods"].includes(id) && evidence.readyEndpoints === 0;
    }
    details.replaceChildren(element("small", "topology-kicker", type(node)),
      element("h3", "", name(node)));
    if (node.workload) details.append(element("p", "topology-resource", node.workload));
    if (node.id === "sandbox" && evidence.sandbox) {
      details.append(element("p", "topology-resource", t("topology.sandbox_id", {id: evidence.sandbox})));
    }
    if (node.id === "provider" && (evidence.stub || evidence.backend)) {
      details.append(element("p", "topology-resource", evidence.stub ? t("topology.stub") : evidence.backend));
    }
    if (node.id === "checkout") {
      if (evidence.readyEndpoints != null) details.append(element("p", "", note(node)));
      if (evidence.httpStatus != null) details.append(element("p", "topology-resource", `GET /ready · HTTP ${evidence.httpStatus}`));
    }
    if (node.id === "checkout" || node.id === "checkoutPods") {
      for (const pod of evidence.pods ?? []) {
        const item = element("p", "topology-pod");
        item.append(element("code", "", pod.name), element("span", "", t(pod.ready ? "topology.ready" : "topology.unready")));
        item.dataset.ready = pod.ready;
        details.append(item);
      }
    }
    const list = element("ul", "topology-links");
    for (const edge of related) {
      const state = evidence.edges[edge.id] ?? "configured";
      const item = element("li", "");
      item.dataset.state = state;
      item.append(element("b", "", `${name(nodes.get(edge.from))} → ${name(nodes.get(edge.to))}`),
        element("code", "", edge.call), element("small", "", t(states[state])));
      list.append(item);
    }
    details.append(list);
  }

  trigger.addEventListener("click", () => {
    paint();
    dialog.showModal();
  });
  return (next, language) => {
    const key = JSON.stringify([next, language]);
    if (signature === key) return;
    signature = key;
    evidence = next;
    if (dialog.open) paint();
  };
}
