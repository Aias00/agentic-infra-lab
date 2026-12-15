# Experiment designs

## OpenSandbox and Kubernetes Agent Sandbox

On 2026-12-14 we compared OpenSandbox 1.2.1 and Kubernetes Agent Sandbox v1.0.12 on the same ARM64 worker. Cold start ranges overlapped. Once ready, the Agent Sandbox path ran short commands and transferred files faster. After deletion, OpenSandbox Pods disappeared from the Kubernetes API sooner. Local continues to use OpenSandbox.

### Results

Medians in milliseconds. Sample counts are per manager. Cold runs create a fresh sandbox with images already cached. Time to first command ends when Python returns the expected kernel and UID.

| Measurement | Samples | OpenSandbox | Kubernetes Agent Sandbox |
| --- | ---: | ---: | ---: |
| Cold request to manager readiness | 12 | 1,988 | 2,044 |
| Cold request through first command | 12 | 2,231 | 2,097 |
| Warm acquisition through first command | 8 | 223 | 125 |
| Concurrent cold requests through first command, per request | 4 pairs | 2,191 | 2,040 |
| Short Python command in a ready sandbox | 12 × 5 | 237.5 | 25.8 |
| Upload / download 1 MiB | 12 | 21.1 / 10.7 | 8.0 / 7.3 |
| Upload / download 8 MiB | 12 | 73.1 / 31.3 | 22.8 / 12.1 |
| Upload test image, run normalize and retrieve output | 12 | 392.7 | 156.6 |
| Delete acknowledgement | 12 | 12.2 | 4.3 |
| Delete request until Pod disappears | 12 | 802 | 4,617 |

- **Startup and execution.** Cold first-command ranges overlapped at 2.18–2.87 and 2.01–3.18 seconds respectively. Median command times differed by a factor of 9.2. The OpenSandbox SDK used the server proxy to execd. The other client obtained a Claim and used sandboxd directly over gRPC and REST. Client, transport and execution service costs are included. The controller's contribution cannot be isolated from these measurements.
- **Warm capacity.** As in the demo, the OpenSandbox application held a ready instance before timing began. The other path timed the Claim request and allocation. All eight Claims mapped to previously ready Pods. The test excluded advance provisioning and replenishment. Other OpenSandbox pooling implementations were outside its scope.
- **Reclamation.** The client checked the Kubernetes API every 100 ms from delete until the Pod disappeared. Both APIs acknowledged deletion quickly. The extra delay with Kubernetes Agent Sandbox deserves investigation for workloads that wait for reclamation. This metric does not establish when disk or RAM was released.
- **Isolation and recovery.** Both returned 200 for the allowed proxy destination and 403 for the denied one. Direct access to an in-cluster control endpoint reachable from the client timed out. Both accepted another command after exit code 17. With a 60-second TTL, Pods disappeared after 60.52 and 61.55 seconds respectively. Network, failure and expiry checks ran once per manager.
- **Idle cost.** One idle instance per manager ran concurrently. Six kubelet reads, deduplicated by timestamp, yielded median working sets of 23.72 and 25.52 MiB. CPU counter deltas over about 50 seconds averaged 0.35 and 5.62 millicores. The latter ran a one-second HTTP readiness probe. The OpenSandbox controller and server used 29.32 and 121.61 MiB respectively, and the Agent Sandbox controller used 21.67 MiB. These short observations exclude shared Kubernetes, client, MCP and routing costs and do not predict capacity.

### Controls and scope

Apple M4 Pro, Colima with 6 CPUs and 12 GiB, Kind running Kubernetes v1.34.3. Both managers ran the same main image ID on one ARM64 worker with gVisor, UID 10001, 1 CPU and 512 MiB. One unscored smoke run per manager preceded the measurements. Cold, warm and paired runs alternated which manager went first. All 24 synthetic 2048 × 1536 images produced 1536 × 1152 JPEGs with identical SHA-256. NetworkPolicy restricted egress to the proxy. The comparison used a separate namespace, an init container to inject sandboxd and a temporary client with scoped permissions. No model or paid image calls were made, and the demo MCP service stayed unchanged. Pairs of requests do not establish maximum throughput.

### Review offline

From the repository root, use Python 3.11+ with the standard library. The script checks counts, image identity, output hashes, warm pool hits, egress and failure recovery, then prints medians and ranges.

```sh
python3 experiments/sandbox/summarize.py
```

The 60 rows in `experiments/sandbox/records/samples.jsonl` omit run IDs and use aliases for Pod names. The separate idle readings are in `idle.jsonl`. We collected the records in batches and smoke-tested an earlier version of the combined runner.

### Repeat on an existing Kind cluster

Use a dedicated ARM64 Kind lab. The runner leaves cluster and controller installation to the operator and keeps the demo backend unchanged. Prepare the following first.

- IPv4 and a CNI enforcing NetworkPolicy. Use the repository's gVisor RuntimeClass and label exactly one worker `agentic-infra-lab/gvisor=true`. Import `docker.io/library/ail-demo:dev` built from `apps/demo` and cache the execd and sandboxd images.
- Local's OpenSandbox gVisor configuration, the `opensandbox-api-key` Secret in `opensandbox-system`, the `sandbox-isolation` policy in `opensandbox` and Agentgateway egress routes. Gateway ingress must allow TCP 3128 from both `opensandbox` and `ail-compare`. The runner leaves gateway policy unchanged.
- [Agent Sandbox v1.0.12 with extensions](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12) and an empty `ail-compare` namespace. Run one replica of each controller and the OpenSandbox server. Host kubectl needs permission to manage the temporary fixture and read kubelet stats via the node proxy.
- Host tools include kind, kubectl, Python 3.11+, pip, PyYAML, curl, tar and protoc 36.2. The host downloads and verifies the client files from GitHub and PyPI. Only the temporary client Pod installs the gRPC dependencies.

Replace `my-lab` with the cluster name and use its Docker context. These commands create temporary resources in the cluster.

```sh
KIND_CLUSTER=my-lab experiments/sandbox/run.sh --smoke
KIND_CLUSTER=my-lab experiments/sandbox/run.sh
```

Results go to `.out/sandbox-run.*`. The exit handler removes the run's fixture and keeps the namespaces, controllers and CRDs. After a forced termination, check for remaining resources using the printed `ail.run` label.

See [Future plans](../docs/roadmap.md) for experiment status. The earlier protocols are available with `git show 30c5890:experiments/README.md`.
