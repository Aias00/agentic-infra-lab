// One Pi agent and transcript per job. The parent owns both authentication and MCP.
import { createInterface } from "node:readline";
import { Agent } from "@earendil-works/pi-agent-core";
import { streamSimple } from "@earendil-works/pi-ai/api/openai-completions";

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })[Symbol.asyncIterator]();
const send = message => process.stdout.write(JSON.stringify(message) + "\n");
async function receive() {
  const line = await lines.next();
  if (line.done) process.exit(0);
  return JSON.parse(line.value);
}

const config = await receive();
const model = {
  id: config.model, name: config.model, api: "openai-completions", provider: "gateway",
  baseUrl: config.url, headers: { traceparent: config.traceparent },
  reasoning: false, input: ["text"], contextWindow: 8192, maxTokens: config.diagnosis ? 768 : 256,
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
  compat: { supportsStore: false, supportsDeveloperRole: false, maxTokensField: "max_tokens" },
};
const tools = config.tools.map(tool => ({
  name: "mcp__tools__" + tool.name, label: tool.name,
  description: tool.description || tool.name, parameters: tool.inputSchema,
  async execute(id, args) {
    send({ type: "call", id, name: tool.name, args });
    const result = await receive();
    if (result.isError) throw new Error("MCP tool failed");
    return { content: result.content, details: {} };
  },
}));

let turns = 0;
const agent = new Agent({
  initialState: { model, tools, systemPrompt: config.systemPrompt },
  toolExecution: "sequential", // one outstanding request on the pipe
  streamFn(model, context, options) {
    if (++turns > 12) throw new Error("Pi turn limit reached");
    return streamSimple(model, context, { ...options, apiKey: "unused", maxTokens: model.maxTokens, maxRetries: 0 });
  },
});
send({ type: "ready" });
while (true) {
  const { prompt } = await receive();
  try {
    await agent.prompt(prompt);
    let last = agent.state.messages.at(-1);
    // Resume a broken read-only diagnosis once, retaining completed tool results.
    if (config.diagnosis && last?.stopReason === "error" &&
        /terminated|premature close|stream ended without finish_reason/i.test(last.errorMessage ?? "")) {
      agent.state.messages = agent.state.messages.slice(0, -1);
      await agent.continue();
      last = agent.state.messages.at(-1);
    }
    if (last?.role !== "assistant" || last.stopReason !== "stop") {
      throw new Error("Pi model turn failed");
    }
    send({ type: "done", text: last.content.filter(c => c.type === "text").map(c => c.text).join("") });
  } catch {
    // Provider errors can include private request data. Never echo them to the UI.
    send({ type: "error" });
    break;
  }
}
