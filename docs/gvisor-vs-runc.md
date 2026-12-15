# Runtime cost of runc and gVisor

On 2026-12-14 we compared the two runtimes on one ARM64 worker under OpenSandbox 1.2.1 and Kubernetes Agent Sandbox v1.0.12. With gVisor, median cold time through the first command increased by **23.9 ms and 5.5 ms** respectively. The small-file loop took **2.87 and 2.45 times** as long as under runc. For a file-heavy workload, repeat the test with representative file sizes and counts.

[Local](local.md) keeps gVisor as its default. Only fixed synthetic workloads ran under runc. The four egress checks produced identical results, which cannot establish equivalent runtime isolation.

## Results

Compare adjacent columns within each manager. Latencies and working sets are medians. CPU is an average over the sampling interval. The client contacted each manager directly, excluding MCP, model and image services from the timings.

| Measurement | OpenSandbox runc | OpenSandbox gVisor | K8s Agent Sandbox runc | K8s Agent Sandbox gVisor |
| --- | ---: | ---: | ---: | ---: |
| Cold through first command (ms) | 2,169.8 | 2,193.6 | 2,068.4 | 2,073.8 |
| Warm through first command (ms) | 215.4 | 221.9 | 115.0 | 125.9 |
| Concurrent first command per request (ms) | 2,222.7 | 2,158.9 | 2,084.4 | 1,988.4 |
| Short Python command when ready (ms) | 211.9 | 217.3 | 6.1 | 10.0 |
| SHA-256 compute (ms) | 87.69 | 88.67 | 86.42 | 87.68 |
| 256 cycles of 4 KiB write, read and delete (ms) | 6.18 | 17.72 | 6.32 | 15.47 |
| Upload / download 8 MiB (ms) | 32.84 / 13.75 | 51.56 / 14.80 | 7.17 / 5.76 | 7.93 / 5.75 |
| Upload, normalize and retrieve image (ms) | 268.3 | 303.6 | 58.4 | 96.5 |
| Delete request to Pod disappearance (ms) | 935.7 | 732.4 | 4,749.9 | 4,644.0 |
| Idle Pod working set (MiB) | 6.26 | 24.33 | 8.21 | 25.33 |
| Idle CPU (millicores) | 0.09 | 0.39 | 0.41 | 4.19 |

## Verify the measurements

Run these commands from the repository root with Python 3.11 or later. Both use only the standard library and require no cluster or credentials.

```sh
python3 experiments/runtime/summarize.py
python3 -m unittest experiments.runtime.test_runtime
```

The [workload records](../experiments/runtime/records/kind.jsonl) cover 104 distinct Pods. Pod names use aliases and run IDs have been removed. The script checks counts, round indexes, runtime, UID, image identity, output hashes, pool hits, egress, error recovery and expiry. The last column is gVisor minus runc. No first command required a retry. The [idle readings](../experiments/runtime/records/idle.jsonl) were collected separately.

## How we measured

- **Controls.** An Apple M4 Pro ran Colima with 6 CPUs and 12 GiB and a Kind cluster running Kubernetes v1.34.3. All sandboxes used the same main image ID, UID 10001, 1 CPU and 512 MiB, without service account token or host path mounts. We checked Pod settings and the actual kernel. runc 1.2.9 reported `6.8.0-117-generic` and runsc release-20261123.1 reported `4.19.0-gvisor`.
- **Allocation and teardown.** Each combination had 12 cold runs with cached images, 6 warm runs and 3 pairs of concurrent requests. Runtime order alternated each round. First-command timing ran from the request until Python returned the kernel and UID. Concurrent timings are per request. We polled the Kubernetes API every 100 ms after deletion. Pod disappearance does not establish when the node released resources.
- **Manager differences.** Two temporary OpenSandbox servers on the other worker shared a controller and proxied requests to execd. Warm timing began when the client took a prepared instance. Agent Sandbox used separate templates and warm pools. Timing included the Claim request and all 12 Claims hit previously ready Pods. The client used sandboxd directly over gRPC and REST. Cross-manager differences include transport and readiness probe costs.
- **Workload.** Each cold run included five more short Python commands, verified 1 and 8 MiB round trips, then uploaded a 2048 × 1536 synthetic image, ran [normalize](../apps/demo/sandbox/normalize.py) and retrieved the result. All 48 outputs were 1536 × 1152 JPEGs with the same SHA-256. Only the hashing and small-file loops used in-sandbox timers. The client measured the other latencies.
- **Idle cost.** For each manager we kept one idle Pod per runtime side by side. We took six kubelet readings about ten seconds apart and deduplicated timestamps. CPU comes from cumulative counter deltas over 38–60 seconds. These figures exclude management services and whole-VM overhead.
- **Functional checks.** Each combination ran one check per behavior. The proxy returned 200 for allowed access and 403 for denied access. Direct access to an in-cluster service reachable by the client timed out. Each sandbox accepted another command after exit code 17. Pods with 60-second TTLs disappeared 60.7–61.9 seconds after the request. Malicious workloads, node failures and high concurrency were outside scope.

## Repeat the two in-sandbox measurements

Run [probe.py](../experiments/runtime/probe.py) in a writable working directory inside each sandbox. It creates the same 8 MiB payload in a temporary subdirectory, reads it once, hashes the in-memory buffer 32 times with SHA-256, then runs 256 cycles of writing, reading and deleting a 4 KiB file. Setup and cleanup are outside the timers. It prints both timings and the digest.

```sh
python3 probe.py
```

This command measures only the environment where it runs. The full data came from separate Kind batches. The included tools recompute the results and repeat the in-sandbox loops. They do not provision a cluster, allocate sandboxes or switch runtimes.
