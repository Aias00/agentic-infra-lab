# OpenSandbox and Kubernetes Agent Sandbox

The first table reports ARM64 measurements collected in batches. The committed ARM64 runner has only had offline checks. A separate AMD64 adaptation completed an end-to-end run on a live Kind cluster.

On 2026-12-14 we compared OpenSandbox 1.2.1 and Kubernetes Agent Sandbox v1.0.12 on the same ARM64 worker. Cold start ranges overlapped. Once ready, the Agent Sandbox path ran short commands and transferred files faster. After deletion, OpenSandbox Pods disappeared from the Kubernetes API sooner. Local continues to use OpenSandbox.

## ARM64 measurements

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

## ARM64 controls and scope

Apple M4 Pro, Colima with 6 CPUs and 12 GiB, Kind running Kubernetes v1.34.3. Both managers ran the same main image ID on one ARM64 worker with gVisor, UID 10001, 1 CPU and 512 MiB. One unscored smoke run per manager preceded the measurements. Cold, warm and paired runs alternated which manager went first. All 24 synthetic 2048 × 1536 images produced 1536 × 1152 JPEGs with identical SHA-256. NetworkPolicy restricted egress to the proxy. The comparison used a separate namespace, an init container to inject sandboxd and a temporary client with scoped permissions. No model or paid image calls were made, and the demo MCP service stayed unchanged. Pairs of requests do not establish maximum throughput.

## AMD64 end-to-end validation

On 2026-12-24 we ran the comparison in a dedicated Kind v0.31.0 cluster on a shared Linux AMD64 host with 2 vCPUs and 8 GiB of RAM. The cluster had one worker, Kubernetes v1.34.3, gVisor release-20261123.1 and Calico v3.31.3. Both paths used the same workload image, UID 10001, 1 CPU and 512 MiB per sandbox. The host resources differed from the ARM64 experiment, so we report the two datasets separately.

In a temporary copy of `af340bc2`, we changed only the architecture check in `run.sh`, the wheel platform in `prepare.py` and the filenames and SHA-256 hashes of the two x86_64 wheels in `versions.yaml`. The workload, fixture, sample counts and summary assertions were unchanged.

The exact [AMD64 patch](../experiments/sandbox/records/amd64-20261224/amd64.patch) and [input checksums](../experiments/sandbox/records/amd64-20261224/inputs.sha256) are retained with the dataset. Applying the patch to `af340bc2c93c21e66494c6c588d647bf5a654264` reproduces all seven recorded input checksums. The pinned files are `grpcio-1.83.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` and `protobuf-7.36.2-cp310-abi3-manylinux2014_x86_64.whl`. Their hashes appear in the patch and the [hashed requirements](../experiments/sandbox/records/amd64-20261224/amd64-requirements.txt).

To inspect the exact historical configuration, create a separate checkout from the repository root and verify its inputs. These commands do not run the experiment.

```sh
git fetch origin refs/pull/30/head
git worktree add --detach .out/sandbox-amd64 af340bc2c93c21e66494c6c588d647bf5a654264
git -C .out/sandbox-amd64 apply "$PWD/experiments/sandbox/records/amd64-20261224/amd64.patch"
(cd .out/sandbox-amd64 && sha256sum -c ../../experiments/sandbox/records/amd64-20261224/inputs.sha256)
```

The patch describes the measured baseline. Current runner cleanup and offline validation include later review fixes. Use the current summary script to recheck the recorded data.

The first smoke test failed because the worker lacked gVisor's `gvisor_sentry`. After installing the matching `gvisor-bin/` files, we ran the full script from the start. It exited with code 0. After two unscored smoke tests, 60 distinct Pods covered cold starts, warm acquisition, paired requests, egress, command failure recovery and expiry. All 24 cold-run JPEGs had the same SHA-256, all eight warm Claims hit the pool and the runner collected six idle snapshots. No test resources remained after cleanup.

The AMD64 cold first-command ranges overlapped (3.75–5.85 s and 3.29–5.27 s). The following medians in milliseconds use the same definitions as the ARM64 table.

| Measurement | Samples per manager | OpenSandbox | Kubernetes Agent Sandbox |
| --- | ---: | ---: | ---: |
| Cold request through first command | 12 | 4,594.52 | 4,457.34 |
| Short Python command in a ready sandbox | 12 × 5 | 358.23 | 105.31 |
| Upload test image, run normalize and retrieve output | 12 | 1,117.68 | 771.41 |
| Delete request until Pod disappears | 12 | 2,160.01 | 4,574.47 |

## Review offline

From the repository root, use Python 3.11+ with the standard library. The script checks counts, image identity, 64-character hexadecimal SHA-256 digests, warm pool hits, egress, failure recovery and the expiry window, then prints medians and ranges. A TTL sample must be finite, at least 59 seconds and less than 195 seconds. The lower bound allows second-rounded Claim deadlines. The upper bound covers the runner's 85-second first-command timeout followed by its 110-second disappearance wait.

```sh
python3 experiments/sandbox/summarize.py
python3 experiments/sandbox/summarize.py experiments/sandbox/records/amd64-20261224
python3 -m unittest experiments.sandbox.test_summarize
bash -n experiments/sandbox/run.sh
```

The first command reads the ARM64 records under `experiments/sandbox/records/`. The second reads the separate AMD64 directory. Each dataset has 60 sanitized rows in `samples.jsonl` with aliases for Pod names and six readings in `idle.jsonl`. The AMD64 directory also includes the unscored `smoke.jsonl`.

## Repeat on an existing ARM64 Kind cluster

**Validation status** — The committed ARM64 runner below has never run end to end on a live cluster. We collected the ARM64 measurements in batches and smoke-tested an earlier combined runner. The full live run used the AMD64 adaptation described above.

Use a dedicated ARM64 Kind lab. The runner leaves cluster and controller installation to the operator and keeps the demo backend unchanged. Prepare the following first.

- IPv4 and a CNI enforcing NetworkPolicy. Install the complete gVisor runtime, including the matching `gvisor-bin/` files. Use the repository's gVisor RuntimeClass and label exactly one worker `agentic-infra-lab/gvisor=true`. Import `docker.io/library/ail-demo:dev` built from `apps/demo` and cache the execd and sandboxd images.
- Local's OpenSandbox gVisor configuration, the `opensandbox-api-key` Secret in `opensandbox-system`, the `sandbox-isolation` policy in `opensandbox` and Agentgateway egress routes. Gateway ingress must allow TCP 3128 from both `opensandbox` and `ail-compare`. The runner leaves gateway policy unchanged.
- [Agent Sandbox v1.0.12 with extensions](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12) and an empty `ail-compare` namespace. Run one replica of each controller and the OpenSandbox server. Host kubectl needs permission to manage the temporary fixture and read kubelet stats via the node proxy.
- Host tools include kind, kubectl, Python 3.11+, pip, PyYAML, curl, tar and protoc 36.2. The host downloads and verifies the client files from GitHub and PyPI. Only the temporary client Pod installs the gRPC dependencies.

Replace `my-lab` with the cluster name and use its Docker context. These commands create temporary resources in the cluster.

```sh
KIND_CLUSTER=my-lab experiments/sandbox/run.sh --smoke
KIND_CLUSTER=my-lab experiments/sandbox/run.sh
```

Results go to `.out/sandbox-run.*`. The client registers a unique `ail.request` before each OpenSandbox create and clears it on success. On exit, the runner blocks new registrations, saves outstanding IDs in `pending.txt` and stops the client. It records each matching BatchSandbox in `committed.txt` by request ID. An empty list alone cannot rule out a late create. If any outcome remains unknown, a query fails or the 90-second polling window expires, the runner exits with an error and leaves the remaining fixture in place. The operator needs permission to list and delete BatchSandboxes and list Pods in `opensandbox`.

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

Remove the remaining `ail.run=$run` fixture only when the final query succeeds and returns no BatchSandboxes or Pods.
