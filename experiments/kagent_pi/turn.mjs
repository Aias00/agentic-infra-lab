// One text-only A2A request. No shell, kubeconfig or general-purpose tools.
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { Agent } from "@earendil-works/pi-agent-core";
import { streamSimple } from "@earendil-works/pi-ai/api/openai-completions";

async function run() {
  const lines = createInterface({ input: process.stdin });
  const { value } = await lines[Symbol.asyncIterator]().next();
  lines.close();
  const { prompt } = JSON.parse(value);
  const snapshot = JSON.parse(readFileSync("/opt/pi/checkout.json", "utf8"));
  const { AIL_PI_MODEL: id, AIL_PI_BASE_URL: baseUrl } = process.env;
  if (!id || !baseUrl || !prompt?.trim()) throw Error("missing input");
  // In managed mode the destination-scoped gateway replaces the placeholder.
  const key = process.env.AIL_PI_STANDALONE_ADDR
    ? readFileSync("/tmp/pi-key", "utf8").trim() : "kagent-credential-injected";
  const model = {
    id, name: id, baseUrl, api: "openai-completions", provider: "gateway",
    reasoning: false, input: ["text"], contextWindow: 8192, maxTokens: 512,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    compat: { supportsStore: false, supportsDeveloperRole: false, maxTokensField: "max_tokens" },
  };
  let calls = 0, reads = 0;
  const tool = {
    name: "read_checkout", label: "Read checkout snapshot",
    description: "Read the checkout Deployment's captured replica count, container port and readiness probe port.",
    parameters: { type: "object", properties: {}, additionalProperties: false },
    async execute(_id, args) {
      if (Object.keys(args).length || ++reads > 2) throw Error("invalid tool request");
      return { content: [{ type: "text", text: JSON.stringify(snapshot) }], details: {} };
    },
  };
  const agent = new Agent({
    initialState: { model, tools: [tool], systemPrompt:
      "Read-only diagnosis. Call read_checkout once before answering. Report the observed probe and serving ports, " +
      "then recommend a fix without applying it. Reply in the user's language. Do not invent current cluster state." },
    toolExecution: "sequential",
    streamFn(m, context, options) {
      if (++calls > 4) throw Error("model limit exceeded");
      return streamSimple(m, context, { ...options, apiKey: key, maxTokens: 512, maxRetries: 0 });
    },
  });
  await agent.prompt(prompt);
  const last = agent.state.messages.at(-1);
  if (last?.role !== "assistant" || last.stopReason !== "stop" || !reads || calls < 2) {
    throw Error("incomplete diagnosis");
  }
  const output = last.content.filter(c => c.type === "text").map(c => c.text).join("").trim();
  if (!output) throw Error("no result");
  return { text: output + "\n[pi-agent-core, model calls=" + calls + ", read_checkout=" + reads + "]" };
}

run().then(result => console.log(JSON.stringify(result))).catch(() => {
  console.error("Pi turn failed");
  process.exitCode = 1;
});
