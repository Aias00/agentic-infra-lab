# Local deployment

Install OrbStack, Helm, Python 3 with PyYAML, and curl on an Apple silicon Mac. Keep OrbStack running. The first installation needs network access and disk space for pinned downloads and images. See [env.example](../profiles/local/env.example) for machine-specific overrides.

## Commands

From the repository root:

```sh
make provision PROFILE=local
make bootstrap PROFILE=local
make deploy PROFILE=local
make verify PROFILE=local
make demo PROFILE=local
```

| Command | Effect |
| --- | --- |
| `provision` | Creates the OrbStack machine, named `ail-local` by default. |
| `bootstrap` | Installs K3s and gVisor, applies the profile's bootstrap objects and starts llama.cpp on macOS with Qwen3-4B. |
| `deploy` | Applies the ordered charts and manifests in the [Local profile](../profiles/local/profile.yaml), builds and imports the demo image, and configures per-deployment Secrets. |
| `verify` | Checks live prerequisites and submits a sample photo job. |
| `demo` | Opens the loopback gateway entry and prints the catalog URL. The default is `http://127.0.0.1:8088/`. Keep the process running. |
| `destroy` | Stops the model, deletes the VM and removes the kubeconfig. Cached downloads stay in `.out/local/cache` unless `AIL_PURGE=1` is set. |

Downloads use the versions and checksums in [versions.yaml](../versions.yaml). The app can run with the local stub image backend. Configure a paid provider in `.env.local` and redeploy for real image editing. Both browser jobs and the sample run by `verify` can incur charges. [Image configuration](../apps/demo/README.md#the-image-step)

To add Jaeger, run both `make deploy PROFILE=local TRACING=on` and `make verify PROFILE=local TRACING=on`.

## Photo job persistence

The photo application uses a single replica and the 5 GiB `demo-app-data` claim with the cluster's default StorageClass. SQLite stores job metadata and completed timing spans. Inputs and results are files on the same volume. After a restart, completed jobs still serve their pictures. The application reads input bytes only on demand. Queued or running jobs become interrupted failures to avoid repeating an external image request.

The presenter purge action removes finished and failed jobs and their images. On GCE K3s, `local-path` retains the data on the same node across Pod replacement. It does not protect against node loss. Migrating from an existing `emptyDir` requires copying any files you need before replacing the old Pod.

## Existing Kind cluster with HiRoute

On 2026-12-14 a BusyBox Pod on the ARM64 Kind cluster `hiroute-k8s` (Kubernetes v1.34.3) reported `4.19.0-gvisor`. It reached HiRoute readiness before the sandbox policy was applied. The same direct connection timed out afterwards. Agentgateway, OpenSandbox, the simulated llm-d route and monitoring were deployed on this cluster.

Use [kind-hiroute.sh](../hack/local/kind-hiroute.sh) with Docker context `colima-hiroute-k8s`. It gets a temporary kubeconfig for this cluster. The script assumes the [gVisor runtime class](../components/gvisor/manifests/runtimeclass.yaml) and a labelled worker with the pinned runsc, shim and gvisor-bin installed. Kind used containerd config v2 on the tested worker. Its additional handler was `plugins."io.containerd.grpc.v1.cri".containerd.runtimes.runsc` with `runtime_type = "io.containerd.runsc.v1"`. The default remained runc. Recreating a Kind node loses this installation.

```sh
hack/local/kind-hiroute.sh check
# Set AIL_MODEL for HiRoute, or leave it unset to use model.json.
hack/local/kind-hiroute.sh render
```

`render` prints the adapted gateway and demo manifests. For installation, `bootstrap` creates the Local namespaces and cluster-wide Gateway API CRDs. Supply a dedicated Secret named `hiroute-api` in `inference` with an `Authorization` field containing the full bearer header. Then `deploy` builds and loads the image and applies Local with the standard storage class. The Kind build defaults to `public.ecr.aws/docker/library/python:3.12-slim` (override with `AIL_BASE_IMAGE`). The `load-image` action imports an existing demo image into each running worker through containerd. The optional `release` installs the rollout fixture. `demo` forwards the public listener to loopback on port 8088. These actions use the same script. The Kind path skips PowerContext, Qwen and the OrbStack lifecycle.

By default, both demos use Agentgateway to reach `http://hiroute-gateway.hiroute-validation.svc.cluster.local:8317/v1`. A working grant must support streaming Chat Completions with tools. Check the upstream and data policy before sending prompts or rollout evidence. External model warmups and preflight model requests are skipped. Jobs can still incur charges. Image editing uses separate settings.

For a temporary OpenAI-compatible upstream, put only the strings `baseURL` and `model` in the Git-ignored `.out/kind/model.json`. Use an HTTPS API prefix such as `https://api.example.org/v1`. Run `python3 hack/local/kind_hiroute.py secret-name` to print the Secret name for that URL. Provide its `Authorization` field in the `inference` namespace. Keep credentials out of JSON. Changing the address selects a different Secret. An explicit `AIL_MODEL` switches back to the in-cluster HiRoute service and its own Secret. Redeploy to apply changes.

Keep `hack/local/kind-hiroute.sh demo` running and run `hack/local/kind-hiroute.sh verify` in another terminal. It checks the deployments, gateway and page preflight and reports the current rollout fixture state without calling the external model. On the shared cluster, the gateway ingress policy admits the demo namespace, restricts sandboxes to the proxy port and permits monitoring on the metrics port.

On 2026-12-14 both demos called the temporary upstream through the in-cluster Agentgateway, bypassing HiRoute. The agent finished the synthetic photo job in one attempt with the stub image backend. The rollout demo read the Deployment, Pods and events, validated the readiness port mismatch in a sandbox and reached operator confirmation. The sandbox proxy checks returned HTTP 200 and 403 respectively, and direct access was blocked. All 27 Prometheus targets were up and Grafana health returned HTTP 200. Jaeger and PowerContext were off. After some node image pulls timed out, pinned arm64 images were downloaded on the Mac and imported into the workers, using the upstream Aliyun mirror for OpenSandbox.

### Direct HiRoute model calls

On the existing Kind lab, `model hiroute` sends model requests from both applications directly to HiRoute at `/v1/chat/completions`. Agentgateway still provides page ingress, MCP authentication, tool access and sandbox egress. There is no automatic model fallback. Switching restarts both consoles and resets transient process state; persisted photo jobs remain on the demo data volume.

Provision the dedicated `ail-hiroute-direct` Secret in `demo` with a Pod-reachable `baseURL` ending in `/v1`, the `model` and the full `Authorization` header value. Pod loopback refers to the Pod itself. Prefer HTTPS and restrict HTTP to trusted private networks. Only the two consoles mount this Secret. Restart them after rotating the credential. The switch saves the selection in Git-ignored `.out/kind/model-gateway`.

```sh
hack/local/kind-hiroute.sh model hiroute
hack/local/kind-hiroute.sh verify
# Restore the previously configured Agentgateway model route
hack/local/kind-hiroute.sh model agentgateway
```

On 2026-12-14 HiRoute rejected the Harness default `store: false` with HTTP 400. Direct mode omits that default field, leaving retention to upstream configuration. One synthetic photo job and one rollout diagnosis completed seven model calls without any model request appearing in Agentgateway logs. The photo backend used a stub, and diagnosis stopped at operator confirmation. Preflight itself skips external models.

### Switch both demos to Pi

On the ARM64 Kind lab, run the following with both demos installed and idle. The switch rebuilds and restarts the two consoles, resetting transient counters and WebSocket state while retaining persisted photo jobs on the demo data volume. It preserves the model gateway, MCP routes, sandbox manager and checkout fixture. The selection is saved in `.out/kind/harness`. New installations default to DeepSeek Harness.

```sh
hack/local/kind-hiroute.sh harness pi
hack/local/kind-hiroute.sh verify
# To switch back
hack/local/kind-hiroute.sh harness deepseek
```

The client image adds Node 24.19.0 and the official Pi Agent Core and Pi AI packages at 0.83.0. Building requires npm and access to the npm registry. The [Pi process](../apps/demo/ail_demo/pi.mjs) owns the conversation and tool loop. The [Python adapter](../apps/demo/ail_demo/pi_runtime.py) keeps credentials, discovers tools from Agentgateway and limits each call to the job. Pi receives no CLI tools or inherited environment. No model request is made during Pi startup. Both state endpoints report `harness`. To exercise real Pi locally against a simulated stream, run `node --test apps/demo/tests/test_pi.mjs` after building.

On 2026-12-14 Pi completed a synthetic photo with the stub backend through HiRoute, Agentgateway and OpenSandbox with gVisor. The release demo validated the probe mismatch and stopped at operator confirmation. Testing also exposed interrupted HiRoute streams. The read-only diagnosis can resume once per prompt after an interrupted stream, retaining completed tool results. The extra model call can incur usage. The photo workflow does not use this retry. In the final test, two consecutive disconnects exhausted that limit. A new diagnosis recovered from one disconnect and reached confirmation without repeating the deployment read.

### Switch the sandbox manager for both demos

Both directions were tested on Kind on 2026-12-14. Install the two demos and the [Kubernetes Agent Sandbox v1.0.12](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12) controller with extensions first. The gVisor worker needs the matching sandboxd image. The optional client build uses protoc 36.2, pip and the experiment's ARM64 gRPC dependencies. The default OpenSandbox image does not add them.

```sh
hack/local/kind-hiroute.sh sandbox agent-sandbox
hack/local/kind-hiroute.sh verify
hack/local/kind-hiroute.sh sandbox opensandbox
```

Keep the entry forward running. Switching rebuilds the clients and restarts the two consoles and sandbox MCP service, resetting transient process state while retaining persisted photo jobs on the demo data volume. Wait for jobs to finish first. The model route, gateway authentication and checkout probe are preserved. Unused prepared sandboxes expire after at most 30 minutes. A subsequent full deployment defaults to OpenSandbox.

The consoles use a dedicated service account for Claims in `ail-agent-sandbox`. The MCP server can only get a Claim by name and accepts predefined photo demo commands. Sandbox Pods have no service account token and can reach only the egress proxy on port 3128. The consoles display the active backend. See the [experiment report](../experiments/README.md).

As of 2026-12-16, both consoles watch their new Claim by name from the resource version returned by Kubernetes. If the service account cannot watch Claims (HTTP 403), the adapter falls back to GET with delays from 200 ms to 2 s. The MCP service still needs only GET. A replaced Claim with the same name cannot take over a console's existing sandbox handle.

### Optional Kueue admission

Added on 2026-12-17, this opt-in mode reuses the photo and release workflows with Kubernetes Agent Sandbox. Install [Kueue v0.21.2](https://github.com/kubernetes-sigs/kueue/releases/tag/v0.21.2) separately with the [Plain Pod integration](https://kueue.sigs.k8s.io/docs/tasks/run/plain_pods/) enabled. The existing Agent Sandbox backend and `ail-agent-sandbox` namespace must already be installed.

```sh
kubectl apply --server-side -f components/agent-sandbox/kueue.yaml
AIL_KUEUE_QUEUE=ail hack/local/kind-hiroute.sh sandbox agent-sandbox
```

The supplied ClusterQueue has 1,500m CPU, 1 GiB memory and 2 GiB ephemeral-storage quota. The CPU and memory fit one of the template's 1-CPU, 512-MiB sandboxes with a small RuntimeClass overhead. The storage quota covers requests that GKE can inject into the sandbox Pod. Check the actual Pod requests and RuntimeClass overhead when choosing quota. The LocalQueue is named `ail` in `ail-agent-sandbox`. To use an existing queue, set `AIL_KUEUE_QUEUE` to its name. After admission the Pod still needs a node with sufficient resources.

The switch creates a separate `ail-kueue` template and zero-replica pool. Its Pod template carries the queue label. Each sandbox Pod gets an independent Kueue Workload. Both consoles can list Pods and Workloads to observe admission. The MCP service uses its existing Claim GET grant. Application prewarming is disabled in this mode so idle prepared sandboxes do not consume quota.

The photo page and release timeline report quota waiting separately from sandbox startup. `AIL_KUEUE_WAIT_SECONDS` bounds quota waiting, defaults to 600 seconds and accepts 1–3,600 seconds. An empty value uses the default. After admission, the sandbox has 360 seconds to become ready. Expiry or cancellation cleans up the original Claim. Model and harness switches preserve the queue and wait settings. To disable the mode, explicitly clear the queue:

```sh
AIL_KUEUE_QUEUE= hack/local/kind-hiroute.sh sandbox agent-sandbox
```

On 2026-12-17, two concurrent demos shared this queue on a disposable ARM64 Kind v1.34.3 cluster with Agent Sandbox v1.0.12, Kueue v0.21.2 and gVisor. The photo workflow returned a valid 1008 × 672 JPEG. The release workflow waited for quota, then validated the probe mismatch and, after confirmation, restored one ready replica, one ready endpoint and HTTP 200 through the checkout Service. Both sandbox kernels reported gVisor. Agentgateway and MCP ran in the cluster with a local OpenAI-protocol fixture and the stub image backend. Both Claims, Pods and Workloads were cleared.

On GKE amd64, GKE added `ephemeral-storage` requests to the sandbox Pod. Kueue reported `NoMatchingFlavor` until the ClusterQueue covered that resource. With the supplied quotas, the second 1-CPU, 512-MiB Claim was `SchedulingGated` while the first held quota. After deleting the first, the same second Claim reached Ready in 10.305 seconds in this run. Both sandboxd commands succeeded under gVisor as UID 10001. The test Claims, Sandboxes, Pods and Workloads were cleared.

On 2026-12-17 the GKE deployment enabled Kueue for the photo and read-only rollout demos. Both used LocalQueue `ail` and the zero-replica `ail-kueue` pool. Plain Pod admission is scoped to labeled Pods in `ail-agent-sandbox`. GKE retained its 360-second sandbox startup allowance after admission and used a separate 600-second quota wait. In the acceptance run, the photo sandbox returned a valid JPEG with the stub image backend. The release console displayed quota waiting and continued with the same Claim after the photo sandbox released quota. It completed real model diagnosis and reached the confirmation screen.

To reproduce, keep the sandbox pools at zero replicas and use two normal sandbox requests with a quota that fits one. A single photo console's application queue is serial by default, so two photo submissions alone will wait there before reaching Kueue. Concurrent photo and release requests can exercise the shared sandbox quota. Use a stub image backend for a photo check that should avoid image-provider charges.

## Install the release demo

After the base verification passes, run `hack/local/release-demo.sh deploy`. Refresh the catalog and open `/demos/release/`. The script creates the checkout fixture with the readiness fault on first install and preserves the existing Deployment on reinstall.

Base verification checks Pod readiness across namespaces, so it can fail while the checkout fault is active. Repair checkout in the demo before repeating `make verify`. Use the [demo walkthrough](demo.md#kubernetes-rollout-troubleshooting) to validate diagnosis and repair.

## What make verify checks

The script checks the pinned K3s node, Pod readiness, Programmed gateways, local model access through Agentgateway, MCP authentication, sandbox creation and runtime, sandbox egress policy and refusal metrics. It also runs a sample photo job and checks for Jaeger spans when configured. Independent profile checks report their own status. A skipped check is printed with a reason.

## Access K3s from macOS

Run from the repository root. Use the pinned executable under `.out/bin/` if `kubectl` is missing from your PATH.

```sh
export KUBECONFIG="$PWD/.out/local/kubeconfig"
kubectl get nodes -o wide
kubectl get pods -A
kubectl get gateways,httproutes -A
kubectl get events -A --sort-by=.lastTimestamp
```

Use `orb -m ail-local` to inspect the VM itself. Inside it, `sudo systemctl status k3s --no-pager` and `sudo journalctl -u k3s -n 100 -f` show the service status and recent logs.

## Use the local model

On the Mac running the lab, open the [llama.cpp chat UI](http://127.0.0.1:8080/). An OpenAI-compatible client can use `http://127.0.0.1:8080/v1` as its base URL and `qwen3-4b` as its model. The local server binds to loopback and requires no API key. From the repository root, `hack/local/llama.sh status` checks the server and `hack/local/llama.sh start` starts it if needed.

```sh
curl -fsS http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-4b","messages":[{"role":"user","content":"Explain TTFT in one sentence."}],"max_tokens":64}' \
  | python3 -m json.tool
```

Read the response's `usage` for token counts, `timings.prompt_ms` for prefill and `timings.predicted_per_second` for generation speed. To inspect SSE, use `curl -N` with `"stream":true` and `"stream_options":{"include_usage":true}` in the request. The final usage event carries the counts. A streaming client measures TTFT from request start to the first event with model output.

To test the model through Agentgateway, run this in a separate terminal with the lab kubeconfig and repeat the request on port `18080`:

```sh
kubectl -n inference port-forward svc/inference-gateway 18080:80
```

## Traces and metrics

Use **Agent model usage** on either [demo page](demo.md#agent-model-usage) to inspect individual calls and the run total. It works with tracing off. Agentgateway exports aggregate Prometheus histograms, including `agentgateway_gen_ai_client_token_usage` and `agentgateway_gen_ai_server_time_to_first_token`. With Jaeger, inspect model spans by trace ID for attributes such as `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens`. The llama.cpp `/metrics` endpoint is separate and requires the server to start with `--metrics`.

Run each port-forward in a separate terminal with the lab kubeconfig:

```sh
kubectl -n tracing port-forward svc/jaeger 16686:16686
kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80
```

Jaeger is available at `http://127.0.0.1:16686/jaeger/` when tracing is deployed. On the protected lab entry, the Jaeger UI is also available under `/jaeger/`, and the photo timeline offers an **Open in Jaeger** link for its current trace. Grafana at `http://127.0.0.1:3000` includes the **Release drill** dashboard after the release install.

See the [runbook](runbook.md) for rehearsals, access checks and recorded observations.
