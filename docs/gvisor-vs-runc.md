# Runtime cost of runc and gVisor

Across two ARM64 Kind runs, gVisor took longer to write, read and remove 256 small files. Under OpenSandbox, the loop took **2.87×** as long as runc in the original run and **1.68×** in the repeat. Under Kubernetes Agent Sandbox the ratios were **2.45×** and **1.48×**. Idle working sets were **17–18 MiB** larger per Pod. A short Python command took **4–5 ms** longer in the original run and **8–14 ms** longer in the repeat, including the client round trip. Median in-memory SHA-256 times differed by less than 2% in each comparison.

Cold starts varied between runs. The first run favored gVisor under two concurrent requests with both managers. In the repeat, only Agent Sandbox showed that direction. These measurements do not establish a reliable cold-start penalty.

This experiment switches runtimes within each manager. [PR #30](https://github.com/rootsongjc/agentic-infra-lab/pull/30) holds gVisor fixed and compares managers using separate samples.

[Local](local.md) keeps gVisor as its default. Only fixed synthetic workloads ran under runc. The four egress checks produced identical results, which cannot establish equivalent runtime isolation.

## Original results, December 14 Pacific time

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

## End-to-end Kind run, December 24 UTC

The [combined runner](../experiments/runtime/run.sh) at `00a4745` completed in 16 min 49 s (07:44:22–08:01:11 UTC). We used a fresh two-worker Kind cluster with Kubernetes v1.34.3 and containerd 2.2.0 on a shared Colima VM. We rebuilt the workload image and kept the manager and runtime versions fixed. We report the runs separately.

The [four smoke runs](../experiments/runtime/records/kind-20261224/smoke.jsonl) preceded [104 distinct workload Pods](../experiments/runtime/records/kind-20261224/kind.jsonl) and [12 idle snapshots](../experiments/runtime/records/kind-20261224/idle.jsonl). All 12 warm Claims hit ready Pods. No first command needed a retry. All 48 JPEGs matched the original digest. All four combinations passed the egress, command recovery and expiry checks.

| Median | OpenSandbox runc | OpenSandbox gVisor | K8s Agent Sandbox runc | K8s Agent Sandbox gVisor |
| --- | ---: | ---: | ---: | ---: |
| Small-file loop (ms) | 19.69 | 32.97 | 13.43 | 19.94 |
| Short Python command (ms) | 218.10 | 231.71 | 8.22 | 16.64 |
| Idle Pod working set (MiB) | 6.22 | 24.24 | 7.70 | 25.70 |
| SHA-256 compute (ms) | 93.98 | 93.16 | 92.86 | 92.47 |
| Cold through first command (ms) | 2,277.7 | 3,032.7 | 2,074.5 | 2,124.6 |
| Concurrent first command per request (ms) | 3,171.7 | 3,356.7 | 2,574.8 | 2,310.6 |

The OpenSandbox cold median differed by 755 ms on the repeat. The [paired check](../experiments/runtime/paired.py) swaps runtime labels within each of 12 rounds and compares absolute differences of medians over all 4,096 assignments. In manager order, the two-sided cold-start p-values were 0.773 and 0.641 originally, then 0.115 and 0.641 on the repeat. Runtime order alternated, so treat this as a sensitivity check.

After timing ended, deleting server Pods first caused the two Deployments to create replacements. Cleanup finished with no remaining fixtures. The runner now deletes those Deployments first with foreground cascading. A separate Kind check using the same labels and lightweight containers saw two replacements before the change and zero after.

## Verify the measurements

Run these commands from the repository root with Python 3.11 or later. These commands use only the standard library and require no cluster or credentials.

```sh
python3 experiments/runtime/summarize.py
python3 experiments/runtime/summarize.py experiments/runtime/records/kind-20261224
python3 -m experiments.runtime.paired
python3 -m unittest experiments.runtime.test_runtime
```

The fixture suite also needs PyYAML, which CI installs in the same workflow. Run both data and fixture tests and check the runner's shell syntax with these commands.

```sh
python3 -m pip install pyyaml
python3 -m unittest experiments.runtime.test_runtime experiments.runtime.test_fixture
bash -n experiments/runtime/run.sh
```

The original [workload records](../experiments/runtime/records/kind.jsonl) cover 104 distinct Pods. Pod names use aliases and run IDs have been removed. The script checks counts, round indexes, runtime, UID, image identity, output hashes, pool hits, egress, error recovery and expiry. The last column is gVisor minus runc. No first command required a retry. The [idle readings](../experiments/runtime/records/idle.jsonl) were collected separately.

## How we measured the original samples

- **Date and versions.** We ran OpenSandbox 1.2.1 and Kubernetes Agent Sandbox v1.0.12 on 2026-12-14 Pacific time (UTC−08:00). The idle records use UTC. Their timestamps on December 15 at 02:21–02:24 correspond to December 14 at 18:21–18:24 locally.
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

This command measures only the environment where it runs.

## Repeat on an existing Kind cluster

The original measurements used ten separate batches and separate idle sampling. The December 24 repeat used the combined runner below. It runs independently of PR #30.

Use a dedicated IPv4 ARM64 Kind lab with two workers and a CNI that enforces NetworkPolicy. Only run the fixed synthetic workloads under runc. Prepare the following before starting.

- Use runc as the default on both workers. Install gVisor and its [RuntimeClass](../components/gvisor/manifests/runtimeclass.yaml) and label exactly one worker `agentic-infra-lab/gvisor=true`. Load `docker.io/library/ail-demo:dev` built from `apps/demo` on that worker and cache the execd and sandboxd images. Two temporary OpenSandbox servers run on the other worker.
- Install OpenSandbox 1.2.1 (BatchSandbox) and [Agent Sandbox v1.0.12 with extensions](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12) with one replica of each controller. Keep the `opensandbox-server` deployment and service account and the `opensandbox-api-key` Secret in `opensandbox-system`, plus the [sandbox-isolation policy](../components/opensandbox/manifests/sandbox-network-policy.yaml) in `opensandbox`.
- Create an empty `ail-compare` namespace. Configure [Agentgateway egress](../components/agentgateway/manifests/sandbox-egress.yaml) and allow ingress to `inference/inference-gateway` on TCP 3128 from both `opensandbox` and `ail-compare`. The runner leaves gateway policy unchanged.
- Select the lab's Docker context. The host needs kind, kubectl, Python 3.11+, pip, PyYAML, curl, tar and protoc 36.2. Allow kubectl to manage temporary resources and read kubelet stats via the node proxy. The host downloads and verifies client files from GitHub and PyPI. Only the temporary client Pod installs the gRPC dependencies.

Replace `my-lab` with the lab cluster name. The first command runs one workload per combination. The second also collects and summarizes the full matrix.

```sh
KIND_CLUSTER=my-lab experiments/runtime/run.sh --smoke
KIND_CLUSTER=my-lab experiments/runtime/run.sh
```

New records go under `.out/runtime-run.*/`. Replace Pod names with aliases before publishing. The client registers a unique `ail.request` before each OpenSandbox create and clears it on success. On exit, the runner blocks new registrations, saves outstanding IDs in `pending.txt` and stops the client. It records each matching BatchSandbox in `committed.txt` by request ID. An empty list alone cannot rule out a late create. If any outcome remains unknown, a query fails or the 90-second polling window expires, the runner exits with an error and leaves the remaining fixture in place. The operator needs permission to list and delete BatchSandboxes and list Pods in `opensandbox`.

If forced termination bypasses cleanup, select the same Kind context and set `run` to the exact value printed after `ail.run=`. Freeze registration and save the output before stopping the client. A complete snapshot ends with `END`. If the runner already stopped the client, use its saved snapshot.

```sh
kubectl -n opensandbox-system exec ail-compare -- python /tmp/track_creates.py "${run:?}"
```

Only proceed with a complete snapshot. Stop the matching client and check the request labels.

```sh
kubectl -n opensandbox-system delete pod -l "ail.run=${run:?},app=ail-compare"
kubectl -n opensandbox get batchsandboxes.sandbox.opensandbox.io -l "ail.owner=${run:?}" -L ail.request
```

Account for every ID before deleting anything else. Match each ID to a listed BatchSandbox, an entry in `committed.txt` from this run or a definitive server-side outcome. If evidence is missing, keep the fixture and investigate.

```sh
kubectl -n opensandbox delete batchsandboxes.sandbox.opensandbox.io -l "ail.owner=${run:?}" --cascade=foreground --timeout=90s
kubectl -n opensandbox get batchsandboxes.sandbox.opensandbox.io,pods -l "ail.owner=${run:?}"
```

Remove the remaining `ail.run=$run` fixture only when the final query succeeds and returns no BatchSandboxes or Pods. Keep both temporary OpenSandbox servers running until that check passes.
