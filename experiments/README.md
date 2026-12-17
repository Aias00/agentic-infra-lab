# Experiment designs

## Sharing a Claim Watch in the Python SDK

On GKE with Agent Sandbox v1.0.12 and gVisor, **100 pending SDK waits held 100 client connections. A shared Watch held one**. Both approaches resolved all 100 real Claims to the same expected Sandbox names. The client released all observed Watch connections in both arms. This is a capacity limit, with no evidence of a connection leak in this run.

We ran the upstream [async Python waiter](https://github.com/kubernetes-sigs/agent-sandbox/blob/6176a8f8c0fde7de8af4ecfa6d4284e4cd96e031/clients/python/agentic-sandbox-client/k8s_agent_sandbox/async_k8s_helper.py#L179-L265) against a prototype using the same Kubernetes client library. Each arm had its own ApiClient. Both observed the same objects over a local kubectl proxy. The SDK filters by name. The prototype lists once per batch, watches from that list version using a unique batch label and delivers results to the matching waiters.

**Rolling experiment, 2026-12-16 Pacific time.** We registered the 100 distinct names before creation. SDK waits started at resourceVersion 0 without an initial UID. We then created at most three Claims at once, verifying bindings and deleting each group before the next. This measured concurrent waits, not simultaneous startup of 100 Pods. The independent arm made 100 Watch requests. The shared arm made one LIST and three successive Watch requests with a 240 s stream timeout. The peak number of open Watch connections fell 99% and observation requests fell 96%. These counts exclude creation, cleanup and verification. Different Watch lifetimes affect request totals. The median paired time difference (shared minus SDK) was −0.62 ms, the 95th percentile of absolute gaps was 4.26 ms, and one shared result lagged by 240.56 ms. A sub-millisecond median difference does not establish a speedup.

**After creation.** In separate batches we waited after all POST responses, with the SDK using each Claim's UID and resource version. For one Claim the SDK used one request and the shared prototype used two. Across four batches of three the totals were 12 and 8, respectively. All 12 matched. Median wait was 4.933 s in each arm. In one further batch we aborted all four client Watch transports and delayed reconnects for 10 s. Independent snapshots saw 0/3 ready before the cut and 3/3 ready before reconnecting. Both arms recovered 3/3. We did not force a server-side version expiry. [Live records](agent_sandbox/records/sdk-watch.jsonl) store each pair in SDK, shared order. Rolling timers include creation and the first group includes Watch setup. Only paired differences are compared there.

**Connection pool control.** In a [loopback test](agent_sandbox/sdk_pool.py) with synthetic Watch responses we issued one ordinary Claim GET via the same SDK client after all streams opened. We released the responses after about 500 ms. With 100 independent Watches and the default 100 slots of kubernetes-asyncio 36.1.0, the server received the GET only after release in 3/3 trials. Median GET time was 532.42 ms. With 99 Watches it was 1.11 ms. With 100 Watches and 101 slots it was 1.16 ms. Sharing one stream across 100 names took 1.23 ms. Each control reached the server before release in all three trials. This isolates queueing in the client. The artificial delay does not measure GKE response time. [Loopback records](agent_sandbox/records/sdk-pool.jsonl)

The [batch prototype](agent_sandbox/sdk_watch.py) handles a fixed set of successful, labeled v1beta1 Claims. It routes events by name, checks UID, resumes from the last resource version and relists on 410. It lacks the SDK's complete failure handling and per-waiter cancellation semantics. The shared stream also receives changes to already resolved Claims until the batch ends. Measurements cover the client-to-proxy connection. They do not count upstream HTTP/2 sockets or measure API server CPU. No demo settings, access rules or SDK code changed.

Run from the repository root. The [summary](agent_sandbox/summarize_sdk.py) needs only Python. The last two commands use GKE and can provision nodes. They need the lab context, the existing ail gVisor template and authorization to manage temporary test resources and list/watch Claims. Each run creates a zero-replica test pool, uses the previous experiment's reduced requests and cleans up its own objects. No model calls are made.

```sh
python3 -m experiments.agent_sandbox.summarize_sdk

# Use an isolated Python 3.12 environment with the upstream client source.
sdk=$(mktemp -d)
git clone --filter=blob:none https://github.com/kubernetes-sigs/agent-sandbox.git "$sdk/repo"
git -C "$sdk/repo" checkout --detach 6176a8f8c0fde7de8af4ecfa6d4284e4cd96e031
python3.12 -m venv "$sdk/venv"
. "$sdk/venv/bin/activate"
python -m pip install kubernetes==37.0.3 kubernetes-asyncio==36.1.0 aiohttp==3.14.5 httpx==0.29.0 pydantic prometheus-client requests certifi
export PYTHONPATH="$sdk/repo/clients/python/agentic-sandbox-client:$PWD"
python -m unittest discover -s experiments/agent_sandbox
python -m experiments.agent_sandbox.sdk_pool

python -m experiments.agent_sandbox.sdk_watch --live --context "$LAB_CONTEXT"
python -m experiments.agent_sandbox.sdk_watch --live --context "$LAB_CONTEXT" --rolling 100
```

## Watching SandboxClaims on GKE

On 2026-12-16 (Pacific time), **Watch used 15 requests to observe 15 Claims, compared with 378 for fixed polling**. Watch saw readiness first in every primary trial. Fixed polling followed by a median of 228 ms. In the [cold start](agent_sandbox/records/claim-first-events.json), roughly 111 seconds elapsed between the Pod triggering scale-up and being scheduled. Changing the wait strategy does little to address this part of startup.

| [Primary trials](agent_sandbox/records/claim-wait.jsonl) | Fixed 200 ms | Exponential backoff | Watch |
| --- | ---: | ---: | ---: |
| First Claim, node scaled from zero, wait requests | 247 | 61 | 1 |
| Five subsequent single Claims, wait requests | 39 | 24 | 5 |
| Three batches of three Claims, wait requests | 92 | 52 | 9 |
| Total wait requests | 378 | 137 | 15 |
| Total decoded response bytes, excluding stream line separators | 646,893 | 235,606 | 145,808 |
| Median delay behind the first observer, all Claims | 228 ms | 1,010 ms | 0 ms |
| Median delay behind the first observer, concurrent Claims | 228 ms | 1,555 ms | 0 ms |

The [runner](agent_sandbox/claim_wait.py) started all three observers together on each successful POST, rotating their launch order. All used the same local HTTPX connection pool through a loopback kubectl proxy to GKE, with a 360 s deadline. Each required the original UID, Ready=True and a Pod IP. Fixed polling waited 200 ms after each unsuccessful GET. Backoff doubled that interval up to 2 s. Watch selected the Claim by name starting at the POST resourceVersion. It consumed 88 events over 15 streams with no reconnects. Counts exclude shared creation, cleanup and verification. Each Watch held a connection until ready. Request count alone does not measure API server CPU. Times include the remote network path and use a common monotonic client clock. The paired delay is relative to the earliest observation, not the exact transition time.

Single Claims used the lab's zero-replica pool with Agent Sandbox v1.0.12 and gVisor. Watch observed the first Claim at 133.660 s after POST returned. Subsequent single Claims took a median 2.643 s with Watch. Concurrent batches used a separate zero-replica pool with the same sandboxd and a smaller CPU request (250m versus 1 CPU), 512 MiB memory and 128 MiB ephemeral storage requested, without proxy environment variables. Compare strategies within each workload. The lab adapter currently opens a new client per API call and runs inside the cluster, so its production request counts and latency may differ.

The observers reported different resource versions. A separate [confirmation run](agent_sandbox/records/claim-confirm.jsonl) checked two singles and one batch of three. For all five Claims the three reads agreed on the full status, Ready transition time, Sandbox binding and Pod addresses. Version equality alone would have rejected valid observations. Live runs did not exercise connection loss or expired versions. Offline tests cover stream resumption and HTTP or event code 410 recovery.

Run the summary and tests from the repository root with Python 3.11+ and HTTPX. The last two commands create disposable resources and can trigger node provisioning. They require a kubectl context with Claim watch permission, the existing ail template and pool, and rights to manage test resources. The demo Role lacks watch. The experiment left permissions and application behavior unchanged, deleted its resources and made no model calls.

```sh
python3 -m experiments.agent_sandbox.summarize_wait
python3 -m unittest discover -s experiments/agent_sandbox
python3 -m experiments.agent_sandbox.claim_wait --live --context "$LAB_CONTEXT"
python3 -m experiments.agent_sandbox.claim_wait --live --context "$LAB_CONTEXT" --singles 2 --batches 1
```

## Kubernetes Agent Sandbox output and one-shot jobs

On 2026-12-16, two disposable gVisor Pods on GKE reproduced [silent stdout loss in sandboxd Start](https://github.com/kubernetes-sigs/agent-sandbox/issues/2347). In a separate experiment, deleting a completed Pod [ran the one-shot task again](https://github.com/kubernetes-sigs/agent-sandbox/issues/2522). Both sandboxd and the controller were v1.0.12. The shared controller and demo stayed on that version.

| RPC and reader behavior | Correct length and SHA-256 | Exit code 0 | Bytes received per run |
| --- | ---: | ---: | ---: |
| Start, pause 1 s | 6/6 | 6/6 | 2,097,152 |
| Start, pause 7 s | 0/6 | 6/6 | 2,035,712 |
| Demo Execute, unary control | 6/6 | 6/6 | 2,097,152 |

The [stream client](agent_sandbox/stream.py) read over loopback TCP with gRPC bandwidth probing disabled and a 5 ms delay per stdout event. A child wrote 2 MiB of zeros, created a completion marker and exited. On seeing the marker the client paused once. Three pairs per Pod alternated the order of the two pauses. Every long pause lost 60 KiB. This fits the [five-second drain timeout](https://github.com/kubernetes-sigs/agent-sandbox/blob/v1.0.12/packages/sandboxd/pkg/server/process.go#L832-L847) closing the pipe while gRPC was still sending. The [demo adapter](../apps/demo/ail_demo/k8s_sandbox.py) uses unary Execute. Its [control](agent_sandbox/execute.py) requested the same payload with no streaming pause. These checks cover generated output on this setup. [Output records](agent_sandbox/records/output.jsonl)

| After the Claim reported Finished=True/PodSucceeded | Claims with a second successful execution | Successful executions in total |
| --- | ---: | ---: |
| Leave everything in place | 0/3 | 3 |
| Delete only the Pod | 3/3 | 6 |
| Delete the Sandbox | 0/3 | 3 |

Each [one-shot trial](agent_sandbox/oneshot.py) kept the Claim alive and used a zero-replica pool, restartPolicy Never, a 1,800 s completion TTL and shutdownPolicy Retain. We verified the owner chain and one log marker matching the UID of each succeeded Pod. After Pod removal the same Sandbox created a fresh Pod. The Claim temporarily lost its Finished condition and later reported a new completion time. Never governs container restart within a Pod. The [controller can still create a missing Pod](https://github.com/kubernetes-sigs/agent-sandbox/blob/v1.0.12/controllers/sandbox_controller.go#L1947-L1964). Use a stable application operation ID to deduplicate side effects.

We saw no replacement after Sandbox removal during the roughly one-minute observation windows. The upstream report ties that case to [a later change](https://github.com/kubernetes-sigs/agent-sandbox/pull/2390) in v1.0.13. We did not test later releases, wait for TTL expiry or simulate a node drain. The photo demo uses a long-running sandboxd process with OnFailure. These tests made no model calls and cannot establish whether photo edits would be duplicated. [Claim records](agent_sandbox/records/oneshot.jsonl)

Run from the repository root. Each live command needs the active lab context, the existing ail gVisor template in ail-agent-sandbox and permission to manage disposable test resources. It may provision a node. Run the output command twice for two independent Pods.

```sh
python3 -m unittest discover -s experiments/agent_sandbox
python3 -m experiments.agent_sandbox.output --live --context "$LAB_CONTEXT"
python3 -m experiments.agent_sandbox.oneshot --live --context "$LAB_CONTEXT" --rounds 3
```

## Lost responses: sandbox allocation and command retries

On 2026-12-16, replaying a create request after a disconnect allocated **two usable sandboxes in all four trials**. Replaying an append after its output stream broke also produced two writes in all four trials, even though the caller saw exit code 0. These are client policy experiments on GKE Linux/AMD64 with OpenSandbox Server and Python SDK 1.3.1, BatchSandbox and gVisor. They leave the deployed application unchanged.

**[Creating a sandbox](retry/create.py).** A separate observer waited until the new sandbox appeared in a metadata lookup. The client then closed the HTTP connection before any response was readable. In each pair the replay arm sent the same body and `X-Request-ID` again. The lookup arm queried a fresh, random operation label scoped to this run, without relying on the observer's ID. It waited for exactly one match, checked that it was running and verified execd with `/ping`. Zero matches at the deadline or multiple matches stop recovery. There is no automatic resubmission in that case.

| Across four trials per arm | Replay | Lookup |
| --- | ---: | ---: |
| Create requests | 8 | 4 |
| Distinct sandboxes answering /ping | 8 | 4 |
| Original sandbox selected | 0/4 | 4/4 |
| Median time from disconnect to selected sandbox answering /ping | 4.240 s | 3.178 s |

These trials start after a successful control allocation. The extra allocation and cleanup checks are outside the recovery timer. A label helps a single caller recover a lost response. It provides no atomic exclusion between concurrent creators. A server-side idempotency guarantee would also need to handle concurrent submissions and conflicting request bodies.

**[Executing a command](retry/commands.py).** On one shared control sandbox, each command appended one byte to a fresh file, printed a unique marker, then slept briefly. A client-side hook either failed once before entering the HTTP transport or ended the stream after the marker and before the exit event. The SDK file API independently counted bytes. The [demo wrapper](../apps/demo/ail_demo/sandboxes.py) retries exceptions. The conservative arm retries only when the injected fault proves that nothing was sent.

| Four logical commands per case and arm | Demo writes | Conservative writes | Conservative outcomes |
| --- | ---: | ---: | --- |
| No fault | 4 | 4 | 4 exit 0 |
| First attempt stopped before transport | 4 | 4 | 4 exit 0 |
| Stream cut after stdout | 8 | 4 | 4 unknown exit codes |

The demo returned exit 0 in all four truncated cases because the retry succeeded. The conservative arm observed the side effect but could not confirm command completion. Its early return is not a faster successful execution. The hook uses private SDK and HTTPX internals for fault injection. A generic timeout alone cannot prove a request was never sent.

[Raw trials](retry/records/gke.jsonl) · [Runner](retry/run.py) · [Offline summary](retry/summarize.py)

Order alternated within each scenario. The control sandbox was removed before the create pairs. All experiment sandboxes had a 900-second lifetime and were explicitly removed. Run the offline checks from the repository root with the demo's test dependencies. The last command creates temporary resources on the explicitly selected lab and can trigger node provisioning. It needs the existing demo image, the OpenSandbox service and its Secret, plus permission to create the disposable client and check cleanup. No model calls are made.

```sh
python3 -m experiments.retry.summarize
PYTHONPATH=apps/demo python3 -m unittest discover -s experiments/retry
python3 -m experiments.retry.run --live --context "$LAB_CONTEXT" --rounds 4
```

## Pi photo jobs: wait for the edit before calling finish

On 2026-12-16, waiting in the Pi adapter cut median reported text tokens by **62.2%** for a slow image edit. The picture did not appear consistently sooner. This experiment runs only in a temporary client. The deployed demo keeps its current behavior.

Both arms use a fresh OpenSandbox sandbox on gVisor, the same synthetic group photo, the Moon theme, Pi 0.83.0, HiRoute and a real text model on an AMD64 GKE lab. The temporary MCP server exposes the photo tools through Agentgateway and uses the OpenSandbox SDK. The [client](finish/client.py) replaces the image provider with a deterministic, visibly labelled stub. It holds the result for 38,318 ms, based on one observed Magpie edit. Four pairs alternate which arm goes first. All eight jobs finished on the first attempt with one image edit, agent completion and the same decoded RGB digest.

| Per-job median | Poll | Wait | Median paired change (wait − poll) |
| --- | ---: | ---: | ---: |
| `finish` calls | 5 | 1 | −4 |
| Text model calls | 8 | 4 | −4 |
| Total tokens, including cached input | 9,915 | 3,751.5 | −6,167 |
| Uncached input tokens | 2,068 | 953 | −1,110 |
| Output tokens | 581 | 239.5 | −343 |
| Time to visible picture (ms) | 46,583.5 | 46,804 | +219.5 |

In **poll**, [finish.py](../apps/demo/sandbox/finish.py) waits up to seven seconds and asks the agent to try again if needed. In **wait**, the adapter checks the job and sandbox identities and awaits the existing edit task before sending the agent's `finish` call over MCP. This keeps the gateway request short. The image tool still returns immediately. The agent still decides to call `finish`, and the sandbox still produces the labelled file. The application's final-file watcher is unchanged. No storage changes are involved.

Waiting used fewer text calls in every slow pair and displayed the result sooner in two of four. The edit and the original polling overlap, so removing calls mostly saves tokens. In two more pairs with no injected delay, both arms needed one `finish` and four text calls. Token totals include cache hits and cannot establish a billing reduction. The last column takes the median of the within-pair differences. These small samples do not establish tail latency or a success rate for the live image provider.

[Slow trials](finish/records/slow.jsonl) · [Fast trials](finish/records/fast.jsonl) · [Summary code](finish/summarize.py)

From the repository root, recompute the results offline. The tests use the demo's test dependencies.

```sh
python3 -m experiments.finish.summarize experiments/finish/records/slow.jsonl
python3 -m experiments.finish.summarize experiments/finish/records/fast.jsonl
PYTHONPATH=apps/demo python3 -m unittest discover -s experiments/finish
```

To repeat on an existing lab, set `LAB_CONTEXT` to the expected current kubectl context. The [runner](finish/run.py) uses the deployed Pi demo image, its sandbox client configuration, the `demo-app` and `ail-hiroute-direct` Secrets and the internal inference gateway. It creates temporary resources with per-run keys and removes them on exit. Live runs use model quota and may trigger node scaling. For the fast control use `--rounds 2 --delay-ms 0`.

```sh
python3 -m experiments.finish.run --live --context "$LAB_CONTEXT" --rounds 4 --delay-ms 38318
```

## Local validation and upstream reports

The 2026-12-14–15 experiments used synthetic inputs. The [Kind setup](../docs/local.md) describes the working stack. [Offline validation](records/virtual-test-2026-12-15.txt) checked all four profiles (225 passed, 14 skipped). It checks manifests and published metadata. The measurements below came from separate live experiments.

| Investigation | Evidence | Upstream issue and proposed change |
| --- | --- | --- |
| HiRoute Chat Completions and Responses | [Before](harness/records/paired.jsonl), [after](harness/records/paired-post550.jsonl) and [stream outcomes](harness/records/stream-events.json) | Handling store=false [#547](https://github.com/higress-group/HiRoute/issues/547) / [#549](https://github.com/higress-group/HiRoute/pull/549), interrupted streams [#548](https://github.com/higress-group/HiRoute/issues/548) / [#550](https://github.com/higress-group/HiRoute/pull/550) |
| OpenSandbox initial endpoint update | [Controller conflicts and separate replay checks](sandbox/records/opensandbox-replay-and-conflicts.json) | [#3746](https://github.com/opensandbox-group/OpenSandbox/issues/3746) / [#3747](https://github.com/opensandbox-group/OpenSandbox/pull/3747) |
| Idle sandboxd shutdown | [12 runs](sandbox/records/sandboxd-shutdown.jsonl) and [medians](sandbox/records/sandboxd-shutdown.json). The held cases waited about three seconds after readiness. | [#2675](https://github.com/kubernetes-sigs/agent-sandbox/issues/2675) / [#2676](https://github.com/kubernetes-sigs/agent-sandbox/pull/2676) |
| macOS read-only directory copy | The REST comparison in the PR covers modes 0500, 0550, 0555 and 0755 with and without symlinks. | [#2678](https://github.com/kubernetes-sigs/agent-sandbox/issues/2678) / [#2679](https://github.com/kubernetes-sigs/agent-sandbox/pull/2679) |
| macOS PTY startup | [Timing probes](sandbox/records/sandboxd-pty.json) found six empty outputs in 800 instrumented baseline calls, all with exit code zero. | [#2680](https://github.com/kubernetes-sigs/agent-sandbox/issues/2680) / [#2681](https://github.com/kubernetes-sigs/agent-sandbox/pull/2681) |
| gVisor overlay unlink | [Measurements](runtime/unlink/results.json) and [benchstat](runtime/unlink/benchstat.txt) | [#18674](https://github.com/gvisor/gvisor/issues/18674) / [#18675](https://github.com/gvisor/gvisor/pull/18675) |

The links track proposals. Check each PR for its current status. For OpenSandbox 1.3.1, the archive includes [latency](sandbox/records/opensandbox-1.3.1-latency.jsonl), [data paths](sandbox/records/opensandbox-1.3.1-paths.jsonl), [lifecycle](sandbox/records/opensandbox-1.3.1-lifecycle.jsonl), [burst](sandbox/records/opensandbox-1.3.1-burst.jsonl) and [demo](sandbox/records/opensandbox-1.3.1-demos.jsonl) observations.

## OpenSandbox 1.3.1 on Kind

On 2026-12-14 the ARM64 Kind v1.34.3 lab upgraded from 1.2.1 to [1.3.1](https://github.com/opensandbox-group/OpenSandbox/releases/tag/release-1.3.1). A sandbox created before the Server and Controller rollout retained its file and ran a command after reconnection. New gVisor Pods used execd 1.3.1. Both consoles and the MCP service reported Python SDK and MCP 1.3.1. The lab kept Server Proxy and the 200 ms default. The following measurements are in the [run summary](sandbox/records/opensandbox-1.3.1.json).

**Command latency.** Six fresh sandboxes, two for each setting, ran the same Python probe in alternating order through SDK and HTTP, both proxied and direct. For the SDK via Server Proxy, median elapsed times over 16 samples per setting were 218.50 ms at default, 35.52 ms at 20 ms and 14.39 ms at 0 ms. At default the median gap between the completion callback and return was 201.83 ms. The temporary overrides used `EXECD_API_GRACE_SHUTDOWN`. All six passed stdout, stderr, exit 17 and recovery checks. This does not establish safe drain settings for all clients.

**Data paths.** A single warm sandbox served all three clients. Each transfer size ran six times per path with SHA-256 verification. Times below are medians in milliseconds. The temporary Ingress Gateway was cluster-internal, accessible only to the test client, and used URI routing. The gateway needed cluster-wide BatchSandbox list/watch for discovery. The production demo route was unchanged.

| Path | 8 MiB upload / download | 32 MiB upload / download | 100 concurrent printf commands, p95 |
| --- | ---: | ---: | ---: |
| Server Proxy | 22.25 / 19.16 | 98.79 / 62.59 | 552.92 |
| Ingress Gateway | 19.95 / 7.05 | 126.36 / 29.59 | 436.58 |
| Direct execd | 18.88 / 6.27 | 109.05 / 26.42 | 406.91 |

Each path ran one batch each at 10, 50 and 100 concurrent commands. All 480 returned the expected output. Separately, two batches of three sandboxes at 1 CPU and 512 MiB each and one batch of ten at 250m and 256 MiB each completed creation, the first command and deletion. These are different workloads. No 100-sandbox or node-failure test was performed. We observed 17 controller update conflicts during the run. No test Pods or BatchSandboxes remained after cleanup. A 35-second timeout returned HTTP 400. One 60-second sandbox disappeared after 61.19 seconds. Egress checks returned 200, 403 and a timeout for direct access.

**Failure modes.** Closing a command stream after the first write and explicitly replaying the append produced two bytes instead of one. In an offline mock the SDK rejected a missing terminal event, but the lab wrapper attempted the command eight times. A reported error without a numeric exit code still became zero in the wrapper. Read errors and failed termination can also be hidden by the wrapper. The synthetic stub photo finished in one attempt. The read-only release diagnosis reached confirmation after one interrupted model request and a retry. No repair was applied.

## OpenSandbox and Kubernetes Agent Sandbox

**Local run, 2026-12-14.** The original comparison used OpenSandbox 1.2.1 as the default for both demos. Evaluate Kubernetes Agent Sandbox v1.0.12 for sessions with frequent short commands and file transfers. For short-lived jobs, first determine whether the next allocation has to wait for the old Pod to disappear.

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
- **Isolation and recovery.** Both returned 200 for the allowed proxy destination and 403 for the denied one. Direct access to an in-cluster control endpoint reachable from the client timed out. Both accepted another command after exit code 17. OpenSandbox rejected the initial 35-second TTL with HTTP 422 because it requires at least 60 seconds. With a 60-second TTL, Pods disappeared after 60.52 and 61.55 seconds respectively. Network, failure and expiry checks ran once per manager.
- **Idle cost.** One idle instance per manager ran concurrently. Six kubelet reads, deduplicated by timestamp, yielded median working sets of 23.72 and 25.52 MiB. CPU counter deltas over about 50 seconds averaged 0.35 and 5.62 millicores. The latter ran a one-second HTTP readiness probe. The OpenSandbox controller and server used 29.32 and 121.61 MiB respectively, and the Agent Sandbox controller used 21.67 MiB. These short observations exclude shared Kubernetes, client, MCP and routing costs and do not predict capacity.

### Controls and scope

Apple M4 Pro, Colima with 6 CPUs and 12 GiB, Kind v1.34.3. Both managers ran the same main image ID on one ARM64 worker with gVisor, UID 10001, 1 CPU and 512 MiB. One smoke run per manager preceded alternating measurements. All 24 synthetic 2048 × 1536 images produced 1536 × 1152 JPEGs with identical SHA-256. NetworkPolicy restricted egress to the proxy. The comparison used a separate namespace, an init container to inject sandboxd and a temporary client with scoped permissions. No model or paid image calls were made, and the demo MCP service stayed unchanged. Pairs of requests do not establish maximum throughput.

### Review and repeat

Run from the repository root. The first command reads recorded data. The last two create temporary resources on the selected local cluster.

```sh
python3 experiments/sandbox/summarize.py
experiments/sandbox/run.sh --smoke
experiments/sandbox/run.sh
```

Raw records live in `experiments/sandbox/records/{samples,idle}.jsonl`. New results go to `.out/sandbox-run.*`. The runner requires the deployed [Kind lab](../docs/local.md), an empty `ail-compare` namespace, the official [v1.0.12 controller with extensions](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12), the matching sandboxd image, Python 3.11+, pip and protoc 36.2. The gRPC client dependencies are installed only in the temporary Pod. The runner removes the fixture on exit and retains the controller, CRDs and namespace. The recorded batches ran separately. The combined runner was smoke-tested.

See [Future plans](../docs/roadmap.md) for other experiments. The earlier protocols are available with `git show 30c5890:experiments/README.md`.

## End-to-end demo comparison

On 2026-12-14 the same Kind cluster ran one OpenSandbox round, three Agent Sandbox rounds and two more OpenSandbox rounds. Each round used a synthetic test card and one rollout diagnosis with the same model group, `group/free-models`. Photo jobs used prepared sandboxes and the stub image backend. Diagnosis allocated a sandbox on demand and stopped at operator confirmation. No repair was applied.

| Median observed by the client | OpenSandbox | Kubernetes Agent Sandbox |
| --- | ---: | ---: |
| Photo job to visible result | 4.935 s | 4.592 s |
| Photo job total tokens | 6,897 | 5,218 |
| Diagnosis to confirmation | 8.142 s | 7.838 s |
| Sandbox validation within diagnosis | 2.741 s | 2.148 s |
| Diagnosis total tokens | 3,466 | 3,445 |

Each backend completed 3/3 photo jobs in one attempt, calling normalize, the image tool and finish in sequence to produce 1008 × 672 JPEGs. Each also completed 3/3 diagnoses, reading the Deployment, Pods and events and validating the proposed readiness port correction from 8081 to 8080. The client polled about every 300 ms. Usage includes the final agent turn after the image appeared. Tool descriptions, arguments and responses differ, and the model group may route requests differently. Three observations per cell cannot establish a general speed or cost advantage.

See `experiments/sandbox/records/demos.jsonl` for each run. After [switching the Kind backend](../docs/local.md), use `python3 experiments/sandbox/demo.py agent-sandbox` or `python3 experiments/sandbox/demo.py opensandbox`. Adding `--repeat` replaces the prior test card and pending diagnosis. This sends test prompts and demo workload evidence to the configured model provider and may incur charges.

## Agentgateway versus direct MCP

Local Kind run on 2026-12-14. **Keep the gateway on the default path.** Discovery was faster directly. Median paired savings for calls on established sessions were just 0.29 and 0.06 ms. This evidence does not explain differences of several seconds in workflow duration.

Arm A used the internal Agentgateway listener and role policies. Arm E called the same MCP services directly. Both arms verified bearer credentials at the servers. HiRoute served `hiroute-kubernetes-fixed-native`. OpenSandbox and gVisor provided execution, with Agentgateway enforcing sandbox egress.

### Protocol overhead

Thirty rounds per path, alternating which arm ran first. Each sample used a new HTTP client. Discovery included initialize, the initialized notification and tools/list. The timed call reused that session. Cells show median / nearest-rank P95 in milliseconds. The last column is the median of the per-round A minus E differences.

| Operation | A via gateway | E direct | Median paired difference |
| --- | ---: | ---: | ---: |
| Discover photo tools | 5.46 / 7.07 | 4.78 / 7.77 | 0.68 |
| Run true in an existing sandbox | 210.75 / 213.52 | 210.01 / 214.06 | 0.29 |
| Discover rollout tools | 6.27 / 7.52 | 5.29 / 6.27 | 1.01 |
| Read checkout Deployment | 7.65 / 10.51 | 7.46 / 8.82 | 0.06 |

All 120 calls passed response validation. Corresponding tool definitions had identical SHA-256 hashes. Missing credentials returned 401. The operator discovered only the sandbox command on the photo endpoint. The forbidden edit returned HTTP 400 with a JSON-RPC error through the gateway and HTTP 200 with MCP isError set directly. The operator had no rollout tools. Neither arm granted the agent write access.

### Workflow results and limits

Each arm ran three synthetic photo jobs and three read-only diagnoses without prewarming. The experiment used the application's Worker, Console, DeepSeek Harness, model relay and live sandboxes. Times include cleanup through workflow exit and exclude the browser. The image backend used a stub.

| Measurement | A via gateway | E direct |
| --- | ---: | ---: |
| Photo success / median duration | 3/3 · 8.617 s | 3/3 · 7.481 s |
| Median photo tokens | 4,942 | 4,968 |
| Diagnosis to confirmation / median duration | 3/3 · 12.238 s | 3/3 · 10.112 s |
| Workflows with all model calls recorded successful | 4/6 | 4/6 |
| Successful model call records | 21/24 | 21/23 |

All six diagnoses proposed changing the readiness port from 8081 to 8080. No repair was applied. Two diagnoses per arm had unsuccessful model call records and incomplete usage, so total rollout tokens are omitted. The raw ok flag requires the workflow goal and all model calls to succeed. These records cannot determine the cause of the failures or attribute the workflow difference to the MCP path.

The two arms shared scoped experiment endpoints. The two-tool photo MCP server ran in the client Pod and allowed only true, normalize and finish in the active experiment sandbox. The other Pod on that node ran the read-only release-reader implementation. Agentgateway ran on a different node, so network hops contribute to the measurement. The deployed photo service's multi-server aggregation, external ingress and egress proxy were outside this comparison. Prometheus sampled a peak gateway working set of 29.5 MiB in the mixed window. The gateway stayed running throughout, so this is not a measure of memory saved by direct calls.

### Repeat

Raw records are under `experiments/mcp/records/`. The last two commands require the local Kind lab with its preloaded demo image, working OpenSandbox and Agentgateway, and the deliberate checkout fault. The runner creates uniquely named services, routes, credentials and network policies, checking ownership before cleanup. Only explicit `--demos` runs send test prompts and demo workload evidence to the configured model and may incur charges.

```sh
python3 experiments/mcp/summarize.py
python3 experiments/mcp/run.py --rpc 30 > .out/mcp-rpc.jsonl
python3 experiments/mcp/run.py --rpc 30 --demos 3 > .out/mcp-live.jsonl
```

## Higress data plane comparison

On 2026-12-14 the Kind lab reran A (Agentgateway), D (Higress) and E (direct) using the same tools, HiRoute model, OpenSandbox and gVisor. The order rotated every round. Both gateways ran on the same worker. Only experimental traffic used D. The original demos continued to use A.

D ran the data plane from the official Higress Gateway 2.2.8 ARM64 image, statically configured with two internal listeners, two worker threads and V8 Wasm. It loaded Key Auth 2.0.1 and MCP Server 2.0.3 with `mcp-proxy`, HTTP transport and legacy protocol strategy. No Higress Controller, Pilot or Console was installed. Server names in initialize responses and an intentionally narrowed tools/list confirmed that the plugin ran. Ordinary tool definition hashes matched across arms. Missing credentials returned 401. Operators could neither edit photos nor access rollout tools. Higress passed the caller identity through to the server, which still enforced role restrictions. These checks do not establish independent per-role tool authorization in Higress.

### Three-arm results

Each cell reports the median / nearest-rank P95 in milliseconds for 30 calls. All 180 results passed validation.

| Operation | A Agentgateway | D Higress native MCP | E Direct |
| --- | ---: | ---: | ---: |
| Discover photo tools | 6.25 / 8.69 | 6.71 / 10.11 | 5.05 / 6.02 |
| Run true in a sandbox | 211.18 / 213.56 | 213.15 / 217.22 | 210.50 / 212.36 |
| Discover rollout tools | 6.77 / 9.02 | 8.49 / 11.03 | 5.57 / 8.24 |
| Read Deployment | 8.29 / 11.29 | 10.87 / 12.88 | 8.20 / 11.92 |

The median paired call differences for D minus A were +2.09 and +2.60 ms respectively. In a separate three-arm run without model calls, D kept Key Auth and HTTP forwarding and disabled its MCP plugin. All 180 calls succeeded. The corresponding differences were +0.01 and −0.38 ms. That forwarding mode did not enforce MCP tool-list filtering.

| Workflow, 3 runs per arm | A | D | E |
| --- | ---: | ---: | ---: |
| Median photo duration | 9.482 s | 8.283 s | 8.744 s |
| Median photo tokens | 4,935 | 4,941 | 4,931 |
| Median rollout duration | 10.441 s | 9.471 s | 8.301 s |
| Business goal reached | 6/6 | 6/6 | 6/6 |
| Workflows with every model call recorded successful | 4/6 | 4/6 | 5/6 |
| Successful model call records | 21/23 | 21/25 | 21/22 |

The agent completed all photos with the stub image backend. All nine diagnoses proposed changing 8081 to 8080 and stopped for confirmation. Five diagnoses had incomplete model records, so rollout token totals are omitted. The sample size and variable model call counts preclude attributing second-scale differences to the gateway.

In the same window, median data plane Pod working sets were 30.0 MiB for A (13 unique kubelet timestamps) and 531.6 MiB for D (14 timestamps). D instantiated the two plugins separately for each listener. The shorter forwarding run captured only one running sample of about 72 MiB. These measurements exclude control planes and do not predict memory limits for other configurations.

### Repeat the Higress experiment

The previous setup also needs crane and worker access to the official registry. The runner verifies plugin SHA-256 hashes. The test preloaded the gateway into containerd on `hiroute-k8s-worker` using ARM64 manifest digest `sha256:609fa7aaa6f40cf542d3869b14f0b7f654830959f1962491c9df56a15fdca1ff`. The final command calls the configured model and may incur charges.

```sh
python3 experiments/mcp/summarize.py experiments/mcp/records/higress.jsonl
python3 experiments/mcp/run.py --higress pass --rpc 30 > .out/mcp-higress-pass.jsonl
python3 experiments/mcp/run.py --higress native --rpc 30 --demos 3 > .out/mcp-higress.jsonl
```

Raw data are in `experiments/mcp/records/higress*`. See the upstream [static Wasm configuration](https://github.com/higress-group/higress/blob/v2.2.8/docs/developers/wasm-runtime-verification/basic-auth-envoy.yaml) and [MCP proxy configuration](https://github.com/higress-group/higress/blob/v2.2.8/plugins/wasm-go/extensions/mcp-server/README_EN.md).

## Runtime cost of runc and gVisor

**Kind run, 2026-12-14.** Both deployed demos continued to use Agentgateway for MCP. Tool discovery from each application returned 200 in the gateway logs for `/mcp` and `/release/mcp`. HiRoute remained the model path. A separate client called each sandbox manager directly, excluding MCP, models and image providers from the timings.

Keep gVisor for agent jobs. Median cold time to first command increased by about 24 and 5 ms across the two managers. Small-file creation, readback and removal took 2.87 and 2.45 times as long as under runc. Compute differences were smaller. Only fixed synthetic workloads ran under runc. Identical network test outcomes do not establish equal isolation.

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

### Test design and limits

- The same M4 Pro ran Colima with 6 CPUs and 12 GiB. Both runtimes used the same Kind v1.34.3 ARM64 worker, image ID and UID 10001. Each sandbox had 1 CPU and 512 MiB, without service account token or host path mounts. We checked Pod settings and the actual kernel. runc 1.2.9 reported `6.8.0-117-generic` and runsc release-20261123.1 reported `4.19.0-gvisor`.
- Runtime order alternated within each manager. Each cell had 12 cold samples, 6 warm samples, 3 pairs of simultaneous requests, a network and error check and an expiry check. These used 104 distinct Pods with cached images. Every cold run included five short commands, 1 and 8 MiB transfers and one synthetic photo. All 48 normalized JPEGs shared one SHA-256. The compute and small-file loops used in-sandbox elapsed time. Compute hashed an in-memory 8 MiB buffer 32 times after one read. Other latencies were client-timed medians. The deletion poll interval was 100 ms. Concurrency and teardown differences are descriptive.
- Two temporary OpenSandbox 1.2.1 servers on the other worker shared the installed controller. Kubernetes Agent Sandbox v1.0.12 used separate templates and pools. OpenSandbox held a prepared instance, while Agent Sandbox allocated by Claim with 12 confirmed pool hits. Compare runtimes within each manager. Cross-manager differences also reflect service proxy, SDK, readiness probes and gRPC transport.
- Working sets are medians over six kubelet reads after timestamp deduplication. CPU uses cumulative deltas over 38–60 seconds. One idle Pod per cell excludes management services and full VM overhead. All four combinations returned 200 for permitted proxy access and 403 for denied destinations, timed out on direct access and ran another command after exit code 17. Pods with 60-second TTLs disappeared in 60.7–61.9 seconds. Malicious workloads, node failure and high-concurrency limits were outside scope.

### Reproduce the runtime check

Records live in `experiments/runtime/records/`. Use the two-manager Kind lab above, an empty `ail-compare` namespace and cached ARM64 images including the `ail-demo:agent-sandbox` driver. The last two commands create temporary fixtures and clean them on exit. Output goes to `.out/runtime-test.*`. The complete measurements ran in batches. The combined entry point was smoke-tested across all four cells.

```sh
python3 -B experiments/runtime/summarize.py
experiments/runtime/run.sh --smoke
experiments/runtime/run.sh
```

## Process groups under gVisor

On 2026-12-15 the unmodified Kubernetes Agent Sandbox v1.0.14 suite [skipped seven tests](https://github.com/kubernetes-sigs/agent-sandbox/blob/v1.0.14/packages/sandboxd/pkg/server/process_test.go#L141-L150) on both gVisor versions. With only the calls to `skipIfGVisor(t)` removed through a Go test overlay, all seven passed in three rounds on each runtime. We could not reproduce the [reported cancellation failure](https://github.com/kubernetes-sigs/agent-sandbox/pull/1379#discussion_r3846525965) here.

| Runtime | Unmodified v1.0.14 | v1.0.14 with overlay | v1.0.12 with overlay | Direct group signals |
| --- | ---: | ---: | ---: | ---: |
| runc 1.2.9 | 7 passed | 21/21 | 6/6 | 150/150 |
| runsc 20261123.1 (installed) | 7 skipped | 21/21 | 6/6 | 150/150 |
| runsc 20261207.4 (temporary) | 7 skipped | 21/21 | 6/6 | 150/150 |

- We ran the same Linux ARM64 test binary per suite as PID 1 in fresh OCI containers on a Kind worker, with UID 10001, Debian 12 dash and a private PID namespace. Two pilot runs lacked the external `true` executable and were repeated after adding it. The table counts top-level tests. The deployed v1.0.12 source has six applicable tests and lacks the shutdown test.
- With the test binary running under a shell, each runtime also passed 25 repetitions each of the v1.0.14 `Start` and `Execute` grandchild cancellation tests. The [standalone probe](runtime/pgid_linux.go) bypassed sandboxd's fallback cleanup. It sent SIGTERM and SIGKILL to a process group with its leader alive, exited but unreaped, or reaped. For each combination, it verified the grandchild's termination signal with `wait4` 25 times.
- The [results](runtime/records/gvisor-lifecycle.json) cover direct OCI execution. Prow, other architectures and the Kubernetes containerd shim path remain untested here. The installed runtime and the sandboxd cleanup logic were unchanged.

[Per-test outcomes](runtime/records/lifecycle-tests.jsonl) include subtests. Suites 2–4 are the three v1.0.14 rounds with the skip calls removed.

## Small files under gVisor

On 2026-12-15, switching from runsc 20261123.1 to 20261207.4 brought no clear improvement in this workload. On the installed release, one batch took 21.70 ms with Python pathlib and 9.67 ms using explicit file descriptors. Both wrote, checked and deleted 256 separate 4 KiB files. Combining records into one file saved more time where independent paths were unnecessary.

| Median ms per 1 MiB batch, 3 CPU quota | runc 1.2.9 | runsc 20261123.1 | runsc 20261207.4 |
| --- | ---: | ---: | ---: |
| 256 files, pathlib, /work | 5.08 | 21.70 | 21.64 |
| 256 files, pathlib, tmpfs | 3.52 | 17.61 | 18.35 |
| 256 files, explicit descriptors, /work | 2.54 | 9.67 | 9.46 |
| One file, 256 unbuffered writes and reads, /work | 0.44 | 1.92 | 1.93 |
| One file, one bulk write and read, /work | 0.41 | 0.68 | 0.64 |

A [separate trace](runtime/records/small-files/calls.json) of four files on each runsc counted 13 calls per file with pathlib (2 openat, 3 fstat, 2 ioctl, 1 write, 2 read, 2 close and 1 unlinkat). The explicit loop also changes path construction and buffering. It assumes complete local transfers of known-size blocks. The test measures cached I/O without fsync.

In a separate pass we grouped operations by type. Deleting 256 files showed the largest absolute gap between the installed runsc and runc (2.54 vs 0.71 ms). The installed runsc took 1.07 ms on tmpfs. [Overlay UnlinkAt](https://github.com/gvisor/gvisor/blob/release-20261123.1/pkg/sentry/fsimpl/overlay/filesystem.go#L1887-L1902) checks for lower layers after removing an upper file. Comparing an image directory with a newly created sibling gave variable results. We could not attribute the gap to a single function. These phase timings do not add up to the pathlib loop.

**Sustained load.** For 20 consecutive pathlib batches in /work, raising the quota from 1 to 2 CPUs changed the median per-run mean from 42.49 to 20.94 ms on the installed runsc, 44.77 to 21.74 ms on the newer release and 4.81 to 4.76 ms on runc. The host observed CPU throttling in all six runs per gVisor version at each of these quotas. The 3 CPU comparison above had no observed throttling. No deployment limits changed.

**Method and records.** Direct OCI on one ARM64 Kind worker, Python 3.12.16 as PID 1 and UID 10001, 512 MiB, 100 ms CPU period. The root was ext4 under runc and the default root:self overlay under runsc. Both had a separate 64 MiB tmpfs. These numbers exclude the managers and differ from the earlier Pod comparison. We rotated all six runtime orders. For the table, we took the median of three timed passes after warm-up in each container, then the median across 12 containers per cell.

Run `python3 -B experiments/runtime/summarize_files.py` offline to validate [operation timings](runtime/records/small-files/full.jsonl), [continuous batches](runtime/records/small-files/sustained.jsonl) and [parent directories](runtime/records/small-files/parents.jsonl). The [workload](runtime/small_files.py) takes the first path (`work` or `ram`) and mode (`full`, `sustained`, `parents` or `trace`) inside a disposable container. The host added runtime, order and cgroup observations to each record.

### Does unlink need to check the upper layer again?

On 2026-12-15, an [experimental patch](runtime/unlink/candidate.patch) skipped the upper-layer StatAt after successful removal while retaining the lower-layer lookup and whiteout handling. Separate instrumentation of 1,024 deletions per directory per build confirmed one fewer upper lookup per deletion. In the image directory, all 1,024 lower checks remained. The [Go probe](runtime/unlink/main_linux.go) checked copy-up, removal and recreation, an open handle after unlink, and rename over a previously deleted name. The upstream test suite was not run.

| Workload | Pairs | Median paired time change | 95% bootstrap interval | Pairs faster |
| --- | ---: | ---: | ---: | ---: |
| Empty files, image directory, directory FD | 36 | −0.01% | −11.53% to +9.90% | 18 |
| Empty files, new directory, directory FD | 36 | −0.96% | −5.59% to +3.33% | 21 |
| 4 KiB files, separate deletion phase, first run | 18 | −11.84% | −17.24% to −2.65% | 14 |
| 4 KiB files, separate deletion phase, repeat | 36 | −6.07% | −11.63% to −3.62% | 26 |
| 4 KiB files, complete pathlib loop, repeat | 36 | −3.30% | −5.20% to −0.82% | 25 |
| 4 KiB files, tmpfs deletion, repeat | 36 | −0.14% | −10.94% to +7.57% | 18 |

The improvement was specific to the 4 KiB workload on overlay. The first complete-loop interval included zero. In separate official runsc profiles, the whole lookup under overlay UnlinkAt accounted for 1.18% (installed) and 0.88% (newer) of sampled Sentry CPU in the image directory, including required lower checks. The profile includes creation and close, while the Go timer covers only deletion. It does not explain the full runtime gap.

Both local builds used the same [generated Go source](https://github.com/gvisor/gvisor/tree/37dfa981d3fd7384cab14095358ceb3fb134c8cf), with unpatched filesystem.go identical to release-20261207.4. The snapshot's bundled systrap program failed to start on ARM64. We regenerated it with the upstream ARM64 generator for both builds. Only the candidate changed overlay code. No installed runtime changed.

[Paired data and profiles](runtime/unlink/results.json) cover one ARM64 worker at 3 CPUs. Each Go run used three warm-ups and 32 batches of 256 empty files per directory (`blt 32`, rotating the order of image, new and tmpfs directories). The Python repeat used the earlier full workload and reversed the initial runtime order. We report the median of per-pair ratios minus one, resampling pairs 10,000 times. One repeat and two official comparison containers lacked throttle counters. All timings were kept.

**Upstream follow-up.** Four overlay package tests passed on Linux ARM64 using generated Go sources. The full Bazel suite was not run. The [benchstat inputs](runtime/unlink/before.txt) and [candidate inputs](runtime/unlink/after.txt) compare sample medians independently. The repeated deletion phase improved by 8.48% (p=0.002), while the full loop did not reach significance (p=0.095). The empty-file tmpfs control was 8.25% slower (p=0.045). The paired table above uses a different statistic. See the [empty-file pairs](runtime/unlink/samples/paired.jsonl), [first Python run](runtime/unlink/samples/python.jsonl), [repeat](runtime/unlink/samples/replication.jsonl), [runc comparison](runtime/unlink/samples/reference.jsonl) and [official releases](runtime/unlink/samples/official.jsonl).

## Pi and DeepSeek Harness

On 2026-12-14 we ran six rounds on ARM64 Kind (Kubernetes v1.34.3) with advance preparation disabled. **Pi showed the picture earlier in all six pairs, by a median of 2.026 seconds.** Both agents completed every photo in one attempt. DeepSeek reached operator confirmation in all six diagnoses. Pi failed twice. This small sample leaves the default harness unchanged.

### Outcomes

| Task | Harness | Goal reached | Goal reached and all model calls successful | Successful / total model calls |
| --- | --- | ---: | ---: | ---: |
| Photo | DeepSeek | 6/6 | 4/6 | 24/26 |
| Photo | Pi | 6/6 | 6/6 | 24/24 |
| Diagnosis | DeepSeek | 6/6 | 3/6 | 18/21 |
| Diagnosis | Pi | 4/6 | 4/6 | 13/17 |

Photos used the same synthetic card, space theme and stub image backend. Every run called the sandbox, image edit and sandbox tools in order and produced a verified 1008 × 672 JPEG. Successful diagnoses used the same Chinese question, read the Deployment, Pods and events, validated the 8081 → 8080 proposal in a sandbox and stopped at operator confirmation. No repair was applied.

Pi failed after reading the Deployment in round 1 and before any tool call in round 6. Both ended with two unsuccessful model calls. DeepSeek reached the goal despite unsuccessful calls in two photos and three diagnoses. The relay requires a successful end of stream to count a call as successful. The records cannot identify the underlying cause or separate client and service behavior.

### Paired results

All columns show medians. The difference is the median of Pi minus DeepSeek within each round. Times are in milliseconds. Startup and first request include all trials. Completion times include cleanup and use pairs where both reached the goal. Picture visibility is measured separately. Rows marked “clean” also require every model call on both sides to succeed. Token counts require clean pairs with complete usage for that field. Missing values are never counted as zero.

| Metric | Pairs | DeepSeek | Pi | Paired difference |
| --- | ---: | ---: | ---: | ---: |
| Photo runtime startup | 6 | 613 | 139.5 | −478 |
| Photo runtime creation to first model request | 6 | 1,148 | 168.5 | −979 |
| Photo visible | 6 | 8,706 | 6,686.5 | −2,026 |
| Photo complete | 6 | 9,890.5 | 7,671.5 | −2,304 |
| Photo complete (clean) | 4 | 9,100.5 | 7,617.5 | −1,174.5 |
| Photo total tokens | 4 | 4,916 | 3,763 | −1,185.5 |
| Photo uncached input tokens | 4 | 870 | 869 | −33 |
| Diagnosis runtime startup | 6 | 591 | 146.5 | −430.5 |
| Diagnosis runtime creation to first model request | 6 | 1,040.5 | 167.5 | −846 |
| Diagnosis complete | 4 | 8,629 | 6,567.5 | −2,061.5 |
| Diagnosis complete (clean) | 2 | 7,050.5 | 6,939.5 | −111 |
| Diagnosis total tokens | 2 | 3,308 | 2,316.5 | −991.5 |

The paired difference in cached photo input was −1,152 tokens, accounting for most of the total difference. Uncached input sums input minus cached tokens across calls. Total tokens alone do not establish cost savings. Only two diagnosis pairs were clean, too few to establish a reliable latency or cost advantage.

### Setup and reproduction

- One temporary client image contained DeepSeek Harness SDK 0.2.2rc2 and Pi Agent Core 0.83.0. Each round ran photos then diagnoses, one harness at a time for each task, alternating which went first each round. Every job started a fresh runtime and sandbox with no advance preparation. Startup covers the first `start()`. First request runs from runtime creation until the local relay receives the request.
- The experiment used the temporary Agentgateway routes and limited tools from the MCP experiment above, the actual Worker and Console, OpenSandbox 1.3.1 and gVisor. Both used HiRoute model alias `hiroute-kubernetes-fixed-native`. DeepSeek received the same three-sentence diagnosis instruction as Pi. The relay set each output limit to 256 tokens for photos and 768 for diagnosis. Message formatting and recovery policies remained specific to each harness. Provider cache state and responses can vary.
- The [per-trial records](harness/records/paired.jsonl) contain only configuration, metrics, tool names and outcome markers. The first two commands run offline. The last needs the existing Kind lab, both client images, the HiRoute grant and checkout in its expected faulty state. It creates temporary resources and sends test prompts and diagnostic evidence to the model, which may incur charges. It writes separate results under `.out/` and leaves console jobs in place.

```sh
python3 -B experiments/harness/summarize.py
python3 -B -m unittest experiments.harness.test_summary
python3 -B -m experiments.harness.run --live --rounds 6 > .out/harness-repeat.jsonl
```

### Repeat after HiRoute #550

On 2026-12-15 both HiRoute replicas ran local revision `83fe9737137a` with [#550](https://github.com/higress-group/HiRoute/pull/550). We kept the same model alias, test card, tools, output limits, order and retry policies. Advance preparation stayed off. The model calls were live, the image backend was a stub and diagnosis stopped at operator confirmation.

**Both harnesses completed 6/6 photos and 6/6 diagnoses. All 84 model calls succeeded.** Pi reached confirmation in 6/6 diagnoses, up from 4/6. Each photo took four model calls and each diagnosis took three. No tools were repeated. DeepSeek and Pi each made 42 calls, using 49,845 and 36,804 tokens respectively. Cached inputs accounted for most of the difference, so these totals alone do not establish cost savings.

| Observation | Before | After |
| --- | ---: | ---: |
| Workflows reaching their goal | 22/24 | 24/24 |
| Successful model calls | 79/88 | 84/84 |
| Transport failures after output began | 9 | 0 |
| Completed streams with late `commentary` | 0/9 | 17/17 |

We filtered by run window and model route, then matched gateway outcomes and total token counts, including missing values, to client calls in request order. In the [sanitized event summary](harness/records/stream-events.json), `n` is the one-based call number within the [original run](harness/records/paired.jsonl) or [repeat](harness/records/paired-post550.jsonl). In 17 responses a message began without a phase and ended with `commentary`. These streams subsequently completed 26 function calls in total and all reached `response.completed`. Model outputs varied between runs. The result applies to the streams observed here.

The table uses the same paired medians as above. All rows have six complete pairs. Times are in milliseconds.

| Metric | DeepSeek | Pi | Paired difference | Rounds with lower Pi value |
| --- | ---: | ---: | ---: | ---: |
| Photo visible | 7,567 | 6,684.5 | −905.5 | 6/6 |
| Photo complete | 8,741 | 7,648.5 | −1,081.5 | 5/6 |
| Photo total tokens | 4,976.5 | 3,757.5 | −1,237 | 6/6 |
| Diagnosis complete | 7,084.5 | 6,902.5 | −450.5 | 4/6 |
| Diagnosis total tokens | 3,329.5 | 2,370 | −962 | 6/6 |

Recompute the new results offline with the following command.

```sh
python3 -B experiments/harness/summarize.py experiments/harness/records/paired-post550.jsonl
```

## OpenSandbox and Agent Substrate

On 2026-12-15 we ran OpenSandbox 1.3.1 and upstream [Agent Substrate v1.0.1](https://github.com/agent-substrate/substrate/tree/v1.0.1) on a dedicated single-node ARM64 Kind cluster. The kagent fork was outside scope. **Substrate's resident worker offered faster allocation and session recovery. Once ready, OpenSandbox completed the image round trip faster in every pair and its idle stack used less memory.** Both demos kept their existing configuration.

### Paired measurements

An M4 Pro ran Kubernetes v1.35.0 in a Colima VM with 6 CPUs and 12 GiB. Each block had 12 pairs with alternating order. Both sides used the same ARM64 workload manifest digest, gVisor release-20261102.0, UID 10001, 1 CPU and 512 MiB. Compare adjacent columns within each block. Times are medians in milliseconds. OpenSandbox created a Pod on demand in both blocks. Substrate used a golden memory snapshot in the first block and disabled golden snapshots in the second. Both had cached images and the same Substrate worker was already running.

| Measurement | Block 1 OpenSandbox | Substrate with golden | Block 2 OpenSandbox | Substrate without golden |
| --- | ---: | ---: | ---: | ---: |
| Creation request to first valid application response | 2,618.97 | 115.92 | 2,505.32 | 202.61 |
| Short Python request when ready | 11.85 | 9.69 | 11.74 | 10.24 |
| Subprocess time inside that request | 9.04 | 8.77 | 8.95 | 9.25 |
| Upload and write / download 1 MiB | 4.63 / 4.60 | 3.83 / 3.07 | 5.03 / 4.73 | 3.13 / 2.62 |
| Upload synthetic photo, normalize and retrieve JPEG | 121.15 | 160.25 | 120.69 | 160.62 |
| Synchronous suspend / resume on next request | HTTP 409 | 150.20 / 166.67 | HTTP 409 | 141.46 / 161.77 |

- **First response.** After starting the same client script, we timed from the host's create request until the client confirmed the UID, kernel and fresh state. OpenSandbox used a port-forwarded REST control API and the Server Proxy for application traffic. The client retried readiness every 50 ms on HTTP 502 or 503. On the other path, `kubectl-ate` created a suspended Actor and the client woke it through an mTLS CONNECT tunnel on the Agentgateway router. Substrate responded first in all 24 pairs. This excludes installation, worker startup and template preparation. The golden snapshot took about 11.45 seconds to prepare once. The management interfaces, transports and reuse strategies differ. These measurements cannot predict startup from empty clusters.
- **Ready instances.** Both sides ran the same fixed HTTP service, launching five short Python subprocesses per instance, 240 in total. The test did not use OpenSandbox's execd command stream. All 48 instances passed byte-for-byte file checks, served another request after exit code 17 and returned valid 1536 × 1152 JPEGs with one common SHA-256. No models, MCP or paid image services were involved.
- **State.** All 24 synchronous Substrate suspensions preserved file contents and the in-memory counter advanced from 2 to 3 after reconnection. Disabling the golden snapshot still allowed session suspension. OpenSandbox returned 409 on all 24 pause attempts. The built-in rootfs snapshot committer does not support this Kubernetes gVisor configuration. The result applies to that combination.
- **Idle cost.** After job cleanup, we summed Pod working sets for each stack at each of six kubelet readings ten seconds apart and took the median. The two OpenSandbox server and controller Pods used 187.57 MiB. The 12 Substrate Pods used 853.20 MiB, including nine control and routing Pods, one idle worker, PostgreSQL and RustFS. The two storage services accounted for 346.14 MiB. This excludes Kubernetes, telemetry, the registry and test clients. The short window may include repeated readings and does not establish capacity.

### Setup and verification

The existing cluster lacked the Pod certificate API. A [separate Kind configuration](substrate/kind.yaml) enabled the certificate features. Substrate v1.0.1's atelet rejected the ARM64 feature `dit` reported by the lab's default runsc release-20261123.1. Both sides therefore used the gVisor archive from upstream's v7 configuration, verified by SHA-256 and staged in the lab RustFS bucket. Kubernetes v1.35.0 rejected the certificate request from `kubectl-ate proxy`. The in-cluster client used a kubelet-projected Pod certificate and retained mutual TLS.

Check the [setup and digests](substrate/records/setup.json), [first block](substrate/records/golden.jsonl), [second block](substrate/records/cold.jsonl) and [idle readings](substrate/records/idle.jsonl) offline with the Python 3.11+ standard library.

```sh
python3 -B experiments/substrate/summarize.py
python3 -B -m unittest experiments.substrate.test_summary
```

The [live runner](substrate/run.py) assumes a preconfigured lab. It does not provision the cluster or managers. Follow the [upstream Kind guide](https://github.com/agent-substrate/substrate/blob/v1.0.1/docs/get-started/quickstart.md) using gVisor, Agentgateway and the `atenet-client` identity. Install OpenSandbox with Local's gVisor values, forward its server on 19314 and provide a dedicated `ail-comparison` Secret with key `api-key` in `ate-system`. The [client](substrate/client.yaml) needs Python and Pillow from the test image. Build `ail-substrate-bench:ab2` from the [Dockerfile](substrate/Dockerfile) and provide the same image to the node and test registry. Create the `ail-runtime` namespace and atespace, apply the [pool](substrate/pool.yaml) and replace the [template](substrate/template.yaml) placeholder with the image reference by digest. Name the second template `bench-cold` and set `snapshotConfig.goldenSnapshotConfig.mode=GOLDEN_SNAPSHOT_MODE_DISABLED`. Use `--pairs 12 --template bench-v2` or `--pairs 12 --template bench-cold` with `--key-file` pointing to the dedicated key file. The runner needs httpx, kubectl and kubectl-ate. This fixed workload did not test concurrency limits, malicious code or complete agent workflows.

## Pi as a kagent Harness

On 2026-12-15, kagent 1.0.1 launched a Pi Agent Core 0.83.0 runtime through its BYO Harness in a dedicated ARM64 Kind v1.35.0 cluster. The kagent controller, PostgreSQL and a single Substrate 1.0.0 gVisor worker ran alongside the original lab. The two demo deployments kept their own Pi processes.

**Scope.** The [adapter](kagent_pi/adapter/main.go) uses kagent's Go bootstrap and private A2A server. Each request starts one [Pi turn](kagent_pi/turn.mjs) with only one read-only tool. The tool reads the [captured checkout ports and ready count](kagent_pi/checkout.json) packaged with the image. Pi gets no kubeconfig. The actor uses a credential placeholder. The Substrate gateway injects the HiRoute credential for the configured destination. This trial used a local HTTP endpoint, with no MCP, live Kubernetes lookup or write operation.

**Observed.** The controller reported a ready golden snapshot. Four separate managed tasks completed, including a follow-up in the same session and two CLI requests. Each reported two HiRoute calls and one tool read, identifying probe 8081 and serving port 8080. Resending the first A2A message with the same message ID returned the same task, context and reply. A new message in that context returned a new task. The [smoke record](kagent_pi/records/smoke.json) separates this from the standalone adapter test. This checks session routing, without demonstrating exactly-once tool execution or Pi memory across turns.

The [trial script](kagent_pi/try.sh) only targets `ail-kagent-pi` on Colima `hiroute-k8s`. It uses a temporary kubeconfig and loopback port forward. The second command creates a session and calls the configured model, which may cost money.

```sh
experiments/kagent_pi/try.sh status
experiments/kagent_pi/try.sh ask
```

To reproduce the setup, use the [separate Kind configuration](substrate/kind.yaml) and [kagent install settings](kagent_pi/install/config.yaml). The CLI dry-run values matched the local cached charts. This experiment disabled the UI and default Harnesses. It used an isolated local registry at `kind-registry.ate-system.svc.cluster.local:5000` and the [worker pool](kagent_pi/pool.yaml) with the verified v7 ARM64 archive in the lab's RustFS bucket. The [build script](kagent_pi/build.sh) requires Go with race support, Docker and the existing ARM64 `ail-demo:pi-opensandbox` image. Serve its OCI image as `ail/pi` in that registry and replace `IMAGE_DIGEST` in the [manifest](kagent_pi/agent.yaml.in) with the manifest digest including `sha256:`. Supply Secret `pi-hiroute` in namespace `kagent` with key `OPENAI_API_KEY`. Keep the model name and URL in the Harness and ModelConfig in sync. This is a local experiment with a preconfigured cluster.

## Live rollout diagnosis with kagent and Pi

On 2026-12-15 the rollout UI switched to `pi-release`. Unlike the snapshot smoke test, the [live Pi turn](kagent_pi/live.mjs) discovers and calls read-only Agentgateway tools through a [restricted relay](kagent_pi/relay.py). A second authenticated relay sends the console's request to kagent over A2A. The [console client](../apps/demo/ail_demo/kagent_runtime.py) validates the returned events and model usage. Events appear when the turn returns, with tool timestamps measured inside the actor. Each turn uses a new Pi child process.

The console independently rereads deployment, pods, events and endpoints, checks them in a fresh OpenSandbox with gVisor and requests sandbox deletion. All 12 diagnoses stopped at operator confirmation with the same 8081 to 8080 proposal. The separate entry-point check matched the A2A task and three MCP reads by trace ID. No repair or reset was requested. The photo demo and the previous console retained their state.

| Median over six pairs | Native Pi | kagent + Pi | Median paired change |
| --- | ---: | ---: | ---: |
| Request to confirmation, ms | 7,890.5 | 8,341.5 | +913.5 |
| Agent diagnosis, ms | 4,633.5 | 5,022 | +451.5 |
| Sandbox validation and disposal request, ms | 2,800.5 | 2,915 | +144.5 |
| Total tokens | 2,368.5 | 2,359.5 | −5 |

[Paired records](kagent_pi/records/diagnosis.jsonl) use the same Chinese question, Pi version, HiRoute model, Agentgateway endpoint and validation code. Each arm completed 18 of 18 model calls. Order alternated. Timings include 100 ms status polling. Subtract within each pair before taking the median. The managed path includes cross-cluster hops and session creation. Model latency varies. These figures cannot isolate controller overhead.

Use [switch.sh](kagent_pi/switch.sh) to change the Service selector without restarting the photo app. A temporary route serves only the updated topology module. The approval policy permits the managed console to reach the existing scoped writer and checkout. Neither relay receives that permission. Switch to native before rebuilding, benchmarking or removing the test cluster. The live comparison sends billable model requests.

```sh
experiments/kagent_pi/switch.sh status
python3 -B experiments/kagent_pi/summary.py
PYTHONPATH=apps/demo python3 -B -m unittest experiments.kagent_pi.test_live
experiments/kagent_pi/switch.sh native
python3 -B experiments/kagent_pi/compare.py --live --pairs 6 > .out/pi-release-repeat.jsonl
experiments/kagent_pi/switch.sh managed
```

The [deployment helper](kagent_pi/deploy_live.sh) assumes both previous lab clusters, the smoke-test image and registry, the demo Pi image on the original nodes and the registry pod's Python image in the kagent cluster. The shared Docker network resolves the two control-plane names. The HTTP NodePorts 32082 and 32083 use separate random keys and are intended only for this private lab. The helper assembles the individual deployment steps used here. The combined script has only been syntax-checked. The two controller copies mount the demo source from a ConfigMap. Rebuilding them resets their own in-memory runs.

## Three-agent AI SRE investigation

On 2026-12-15, the third demo ran at [the local SRE page](http://127.0.0.1:8088/demos/sre/) in the same two Kind clusters. The [fixture](sre/fixture.yaml) deliberately leaves inventory at 0/1 in namespace `ail-sre`. It serves port 8080 while its readiness probe uses 8081. The orders service generates low-rate synthetic HTTP requests. Those requiring inventory return 503 while independent ones succeed. These responses and the telemetry are real lab traffic. The unrelated checkout fixture is unchanged.

The [coordinator](sre/coordinator.py) starts three kagent Agents concurrently with distinct A2A contexts. Each Pi [turn](sre/turn.mjs) has exactly one tool bound to its role. Kubernetes gets only named resources, Prometheus supplies two-minute estimated request counts and the [single-node Loki](sre/loki.yaml) query returns at most 12 sanitized recent log entries. Separate gateway credentials bind each Agent to its own source. The [reader](sre/reader.py) accepts no arbitrary query or resource name. These tools use the lab's HTTP evidence endpoint, without the rollout demo's MCP route.

The coordinator returns all three reports and structured observations to the Kubernetes Agent in its original A2A context. This review uses no tools and adds no fourth Agent. Pi starts fresh for the turn, so the reports are included explicitly. The evidence check tests the workload state, successful and failing requests, log correlation, and mentions of the affected service, status and ports. It does not grade every assertion in the answer. An incomplete investigation skips review. No write or repair actions are offered.

In the [recorded browser run](sre/records/zh-run.json), three reads and seven HiRoute model calls completed in 8.518 seconds including 2.255 seconds for review. Prometheus estimated a 66.86% error fraction. Eight of twelve sampled log entries linked 503 to inventory. The review recommended correcting the probe to 8080. This single run is not a speed comparison.

The [lab script](sre/lab.sh) assumes the existing Pi trial, its registry and cached ARM64 images, the existing monitoring stack and the shared Docker network. The extra WorkerPool, Loki and traffic generator remain active. Loki uses ephemeral storage with 24-hour retention. HTTP NodePorts 32084 and 32085 require separate credentials and are for this private lab only. The new catalog card is enabled by the [route overlay](sre/route.yaml). The web console keeps the latest run in memory. Starting an investigation calls the configured model and may incur charges.

```sh
experiments/sre/lab.sh status
python3 -B -m unittest experiments.sre.test_evidence experiments.sre.test_coordinator
node --test experiments/sre/turn.test.mjs
# Apply to the prepared private lab
experiments/sre/lab.sh deploy
```
