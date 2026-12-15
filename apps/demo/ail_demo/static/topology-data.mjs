// A connection is highlighted only when the current demo records the corresponding call.
// HTTP errors prove an attempt at the listener, not that the upstream handled the request.
function record(edges, id, state) {
  const priority = {attempted: 1, observed: 2, failed: 3};
  if ((priority[state] ?? 0) > (priority[edges[id]] ?? 0)) edges[id] = state;
}

function httpState(status) {
  return /^[45]/.test(status) ? "failed" : /^[23]/.test(status) ? "observed" : "attempted";
}

function activityState(state) {
  if (state === "failed") return "failed";
  return state === "done" ? "observed" : "attempted";
}

export function imageEvidence(job, trace, gateway) {
  const edges = {};
  if (!job) return {edges};
  if (job.origin === "page") edges.entry = "observed";
  if (job.sandbox_id && !job.prepared) edges.provision = "observed";
  for (const step of job.steps ?? []) {
    if (step.tool === "sandbox_command_run" || step.tool === "image_edit_image") {
      record(edges, "agent", "attempted");
      record(edges, step.tool === "image_edit_image" ? "imageTool" : "sandboxTool", "attempted");
    }
  }
  const rows = trace?.id === job.trace_id ? trace?.data.rows ?? [] : [];
  for (const row of rows) {
    const key = row.label?.k;
    const state = httpState(row.status);
    if (key === "tl.turn") {
      if (gateway !== "hiroute") record(edges, "agent", state);
      if (state === "observed") record(edges, "model", state);
    } else if (key === "tl.edit" || key === "tl.tool" || key === "tl.tool.any") {
      record(edges, key === "tl.edit" ? "imageTool" : "sandboxTool", state);
      if (key !== "tl.edit" && state === "observed") record(edges, "sandboxExec", state);
    }
    if (job.backend_real && (key === "tl.request" || key === "tl.request.single")) {
      const result = row.live ? "attempted" :
        ["error", "refused"].includes(row.mark) ? "failed" :
        ["cancelled", "unused"].includes(row.mark) ? "attempted" : "observed";
      record(edges, "provider", result);
    }
  }
  modelUsageEvidence(edges, job.model_usage);
  return {edges, sandbox: job.sandbox_id, backend: job.backend, stub: job.backend_real === false};
}

export function releaseEvidence(run) {
  const edges = {};
  if (run.trace) {
    edges.entry = "observed";
    edges.console = "observed";
  }
  for (const row of run.timeline ?? []) {
    const state = activityState(row.state);
    switch (row.kind) {
      case "model":
        if (run.model_gateway !== "hiroute") record(edges, "agent", state);
        if (state === "observed") record(edges, "model", state);
        break;
      case "reader":
      case "agent_tool":
        record(edges, row.kind === "reader" ? "read" : "agent", state);
        if (state === "observed") {
          record(edges, "read", state);
          record(edges, "readApi", state);
        }
        break;
      case "patch":
      case "inject":
        record(edges, "write", state);
        if (state === "observed") record(edges, "writeApi", state);
        break;
      case "http":
        record(edges, "checkout", state);
        break;
      case "allocate":
        record(edges, "provision", state);
        break;
      case "execute":
        record(edges, "sandboxExec", state);
        break;
    }
  }
  modelUsageEvidence(edges, run.model_usage);
  const endpoints = run.result ?? run.evidence?.endpoints;
  if (run.result?.http_status != null) record(edges, "checkout", httpState(run.result.http_status));
  return {
    edges, sandbox: run.sandbox_id, readyEndpoints: endpoints?.ready_endpoints,
    httpStatus: run.result?.http_status,
    // A completed rollout can have replaced the pods from the earlier diagnosis.
    pods: run.result ? run.result.pod_endpoints ?? [] :
      run.evidence?.pods?.pods ?? endpoints?.pod_endpoints ?? [],
  };
}

// Keep configured backend metadata independent of evidence about completed calls.
export function sandboxBackend(backend) {
  return backend === "agent-sandbox" ? {
    name: "Kubernetes Agent Sandbox", namespace: "ail-agent-sandbox",
    resource: "SandboxClaim", provision: "Kubernetes API · SandboxClaim", execute: "sandboxd · gRPC / REST",
  } : {
    name: "OpenSandbox", namespace: "opensandbox", resource: "Pod",
    provision: "OpenSandbox API", execute: "OpenSandbox executor",
  };
}

// A completed relay observation proves the model call without inventing a span duration.
function modelUsageEvidence(edges, calls = []) {
  for (const call of calls) {
    if (call.ok === true) record(edges, "model", "observed");
    else if (call.ok === false) record(edges, "model", "failed");
  }
}

export function agentHarness(harness) {
  if (harness === "kagent-pi") return "kagent + Pi";
  return harness === "pi" ? "Pi" : "DeepSeek Harness";
}

export function modelGateway(gateway, harness) {
  return gateway === "hiroute" ? {
    name: "HiRoute", request: `${agentHarness(harness)} → HiRoute → Model API`, direct: true,
  } : {
    name: "Model API", request: "Agentgateway → Model API", direct: false,
  };
}
