// A managed Pi turn with the rollout demo's read-only MCP tools.
import { createInterface } from "node:readline";
import { Agent } from "@earendil-works/pi-agent-core";
import { streamSimple } from "@earendil-works/pi-ai/api/openai-completions";

const names = new Set(["deployment", "pods", "events", "endpoints"]);
const credential = "kagent-credential-injected";

function serviceURL(value) {
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
      url.search || url.hash || (url.pathname !== "/" && url.pathname !== "")) {
    throw new Error("Invalid tool service");
  }
  return url;
}

async function run() {
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const { value, done } = await lines[Symbol.asyncIterator]().next();
  lines.close();
  if (done || value.length > 1024 * 1024) throw new Error("Invalid turn");
  const outer = JSON.parse(value);
  const config = JSON.parse(outer.prompt);
  if (typeof config.prompt !== "string" || !config.prompt.trim() ||
      typeof config.systemPrompt !== "string" || !config.systemPrompt.trim() ||
      !/^00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]$/.test(config.traceparent ?? "")) {
    throw new Error("Invalid turn");
  }
  const toolsURL = serviceURL(process.env.AIL_PI_TOOLS_URL);
  const id = process.env.AIL_PI_MODEL;
  const baseUrl = process.env.AIL_PI_BASE_URL;
  if (!id || !baseUrl) throw new Error("Missing model");
  async function request(path, payload) {
    const response = await fetch(new URL(path, toolsURL), {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(20000),
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + credential },
      body: JSON.stringify({ traceparent: config.traceparent, ...payload }),
    });
    if (!response.ok) throw new Error("Read-only tool request failed");
    const body = await response.text();
    if (body.length > 768 * 1024) throw new Error("Tool result too large");
    return JSON.parse(body);
  }
  const listed = await request("/list", {});
  if (!Array.isArray(listed.tools)) throw new Error("Missing tool list");
  const selected = listed.tools.filter(tool => names.has(tool.name));
  if (selected.length !== names.size || new Set(selected.map(tool => tool.name)).size !== names.size) {
    throw new Error("Required read-only tools missing");
  }
  const events = [], usage = [];
  const tools = selected.map(tool => ({
    name: "mcp__tools__" + tool.name, label: tool.name,
    description: tool.description || tool.name, parameters: tool.inputSchema,
    async execute(callId, args) {
      if (!names.has(tool.name) || !args || typeof args !== "object" || Array.isArray(args) ||
          Object.keys(args).length) throw new Error("Tool arguments outside scope");
      events.push({ at_ms: Date.now(), type: "tool/call", data: {
        name: "mcp__tools__" + tool.name, callId, arguments: JSON.stringify(args),
      } });
      const result = await request("/call", { name: tool.name, arguments: {} });
      const content = Array.isArray(result.content)
        ? result.content.filter(part => part.type === "text" && typeof part.text === "string") : [];
      if (!content.length) content.push({ type: "text", text: JSON.stringify(result.structuredContent ?? {}) });
      const message = { toolCallId: callId, content, isError: Boolean(result.isError) };
      events.push({ at_ms: Date.now(), type: "tool/result", data: { message } });
      if (message.isError) throw new Error("Read-only MCP tool failed");
      return { content, details: {} };
    },
  }));
  const model = {
    id, name: id, api: "openai-completions", provider: "gateway", baseUrl,
    headers: { traceparent: config.traceparent }, reasoning: false,
    input: ["text"], contextWindow: 8192, maxTokens: 768,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    compat: { supportsStore: false, supportsDeveloperRole: false, maxTokensField: "max_tokens" },
  };
  let turns = 0;
  const pendingUsage = [];
  const agent = new Agent({
    initialState: { model, tools, systemPrompt: config.systemPrompt },
    toolExecution: "sequential",
    streamFn(m, context, options) {
      if (++turns > 12) throw new Error("Pi turn limit reached");
      const start = performance.now();
      const record = { model: id, ok: false };
      usage.push(record);
      const stream = streamSimple(m, context, {
        ...options, apiKey: credential, maxTokens: m.maxTokens, maxRetries: 0,
      });
      pendingUsage.push(stream.result().then(message => {
        record.elapsed_ms = Math.round((performance.now() - start) * 1000) / 1000;
        record.ok = message.stopReason !== "error" && message.stopReason !== "aborted";
        const values = message.usage;
        // Pi initializes absent usage to zero. Preserve missing usage as unknown.
        if (values && [values.input, values.output, values.cacheRead, values.cacheWrite, values.totalTokens]
          .some(value => Number.isSafeInteger(value) && value > 0)) {
          for (const [key, value] of [
            ["input_tokens", values.input + values.cacheRead + values.cacheWrite],
            ["output_tokens", values.output], ["total_tokens", values.totalTokens],
            ["cached_tokens", values.cacheRead],
          ]) if (Number.isSafeInteger(value) && value >= 0) record[key] = value;
        }
      }));
      return stream;
    },
  });
  await agent.prompt(config.prompt);
  let last = agent.state.messages.at(-1);
  if (last?.stopReason === "error" &&
      /terminated|premature close|stream ended without finish_reason/i.test(last.errorMessage ?? "")) {
    agent.state.messages = agent.state.messages.slice(0, -1);
    await agent.continue();
    last = agent.state.messages.at(-1);
  }
  await Promise.all(pendingUsage);
  if (last?.role !== "assistant" || last.stopReason !== "stop") throw new Error("Pi model turn failed");
  const summary = last.content.filter(part => part.type === "text").map(part => part.text).join("").trim();
  if (!summary) throw new Error("Missing diagnosis");
  return { text: JSON.stringify({ summary, events, usage }) };
}

run().then(result => console.log(JSON.stringify(result))).catch(() => {
  // Provider errors can contain private request data.
  console.error("Pi live turn failed");
  process.exitCode = 1;
});
