# Future plans

The first release is the [Local deployment](local.md) with the [two demos](demo.md). The entries below record candidates for a later release and the verification each still needs.

| Area | Existing work and evidence | Next verification |
| --- | --- | --- |
| Cloud infrastructure | The design specifies a Vultr VPC, a K3s control plane and one L40S GPU worker. The `external-api`, `minimal` and `full` profiles pin charts and manifests. The repository records offline renders and checks. Provisioning is a stub and there is no Terraform implementation. | Provision a clean environment. Apply the profile and verify node readiness, network boundaries, accelerator access and both request paths on the target cluster. |
| Self-hosted inference and accelerator sharing | The cloud profiles describe vLLM for the language model, vLLM-Omni for image editing, HAMi for GPU allocation, and llm-d routing through an Endpoint Picker. The Local profile can start a separate llm-d pool using simulated backends. It exercises routing decisions with synthetic tokens and delays. | Fit the pinned models on a real GPU, verify driver and device integration and repeat load tests with real inference. Recheck image and speech model choices against actual resource use and latency. |
| Sandbox runtime and manager | gVisor is the deployed baseline. Local scripts accept `runc` for comparison. Kata requires a node with nested virtualization and the OrbStack path rejects it. On 2026-12-14 an [ARM64 Kind comparison](opensandbox-vs-agent-sandbox.md) measured startup, files, commands, teardown, egress and idle cost for two managers on gVisor. Earlier probes and design notes cover Kata and Agent Substrate. | Verify full workflows, network isolation and resource cost independently for any alternative. |
| Agent platform | The `full` profile keeps a separate kagent integration with its Agent Substrate dependency. `make deploy-kagent PROFILE=full` acts on the current kubeconfig context. It is an experimental install path. | Validate model and tool routing, policy boundaries, and tracing for a kagent-managed workload. |
| Persistent context | PowerContext and seekdb have manifests and a harness design. Local skips PowerContext unless its unpublished image was built and imported into the node. Neither shipped demo depends on it. | Build the arm64 image, deploy it, then verify write and read across separate agent runs. |
| Observability and concurrency | The current demos use gateway and application telemetry. The earlier design explored Agent Substrate for tracing and alternatives for collector and inference instrumentation. Alternate image adapters also have varying levels of local or simulated evidence. | Validate spans and metrics end to end for each candidate stack. Measure concurrent runs and compare latency, resource use and recovery with the Local baseline. |

## Candidate cloud layout

The earlier design places cluster services on the control node and inference on an L40S worker. The `external-api` profile explores inference through provider APIs. The `minimal` profile adds GPU-backed serving, and `full` layers on kagent. The self-hosted route couples Agentgateway with the llm-d Endpoint Picker and vLLM or vLLM-Omni. The chart and manifest pins remain in [versions.yaml](../versions.yaml).

The 2026-11-27 sizing decision allocated 11 GiB each to two Qwen3-4B replicas, 18 GiB to FLUX.2 [klein] 4B for image editing, and 3 GiB to Whisper. That is a 43 GiB paper budget. Validate usable VRAM, cold start, KV cache capacity and overlapping peak loads before adopting it. The earlier design also considered routing the image provider call through Agentgateway so the app would no longer hold the provider key. That route needs compatibility and tracing checks.

## Experiment criteria

- **GPU sharing and routing.** Verify which replica serves requests, measure throughput and tail latency under mixed inference load, and check whether the GPU shares hold under pressure.
- **Sandbox isolation.** Compare gVisor, Kata and runc with the same workload. Measure startup, teardown, resource use and whether egress policy still holds. Compare alternative managers separately from runtime changes.
- **Context continuity.** Verify that an agent can write and retrieve context in a later job. Record latency and what happens when the context service is unavailable.

The earlier deployment comparison, compatibility matrix, sandbox and observability evaluations, and cloud design remain available in Git. Their status and version notes describe the design or probes at that revision.

```sh
git show 30c5890:docs/deployment-options.md
git show 30c5890:docs/compatibility.md
git show 30c5890:docs/sandbox-options.md
git show 30c5890:docs/observability-options.md
git show 30c5890:docs/design.md
git show 30c5890:docs/roadmap.md
```

[Public summary](../site/roadmap.md)
