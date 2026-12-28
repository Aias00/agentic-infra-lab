---
title: 本地部署
---

# 本地部署

在 Apple 芯片 Mac 上安装 OrbStack、Helm、带 PyYAML 的 Python 3 和 curl。保持 OrbStack 运行。首次安装需要网络和磁盘空间，以下载固定版本的工具、模型和镜像。机器相关的设置见 [env.example](../profiles/local/env.example)。

## 命令

在仓库根目录运行：

```sh
make provision PROFILE=local
make bootstrap PROFILE=local
make deploy PROFILE=local
make verify PROFILE=local
make demo PROFILE=local
```

| 命令 | 作用 |
| --- | --- |
| `provision` | 创建 OrbStack 虚拟机，默认名为 `ail-local`。 |
| `bootstrap` | 安装 K3s 和 gVisor，应用 profile 的 bootstrap 对象，在 macOS 上启动加载 Qwen3-4B 的 llama.cpp。 |
| `deploy` | 按 [Local profile](../profiles/local/profile.yaml) 应用 Chart 和清单，构建并导入演示镜像，配置部署所需的 Secret。 |
| `verify` | 检查运行条件并提交示例照片任务。 |
| `demo` | 打开网关回环入口并打印目录页地址，默认为 `http://127.0.0.1:8088/`。保持进程运行。 |
| `destroy` | 停止模型、删除虚拟机和 kubeconfig。下载缓存保留在 `.out/local/cache`，设置 `AIL_PURGE=1` 时一并清除。 |

下载版本和校验和见 [versions.yaml](../versions.yaml)。照片应用可以使用本地占位后端。若要实际编辑照片，在 `.env.local` 配置付费服务后重新部署。浏览器提交的任务和 `verify` 运行的示例都可能计费。[图像配置](../apps/demo/README.zh.md#图像步骤)

如需 Jaeger，执行 `make deploy PROFILE=local TRACING=on` 和 `make verify PROFILE=local TRACING=on`。

## 照片任务持久化

照片应用使用单副本和 5 GiB 的 `demo-app-data` 卷，存储类沿用集群默认值。SQLite 保存任务元数据和已结束的时间跨度，输入图和结果图保存在同一卷。重启后仍可查看已完成任务的结果，原图按需读取。排队中和运行中的任务标记为中断失败，避免自动重复调用外部图像服务。

演示者清理历史时会删除已完成和失败的任务及其图片。GCE K3s 的 `local-path` 可以在同一节点的 Pod 替换后保留数据，无法防止节点丢失。从 `emptyDir` 迁移时，需在替换原 Pod 前复制要保留的文件。

## 在已有 Kind 集群上使用 HiRoute

2026-12-14，在 ARM64 Kind 集群 `hiroute-k8s`（Kubernetes v1.34.3）上，BusyBox Pod 返回了 `4.19.0-gvisor`。应用沙箱网络策略前可访问 HiRoute 就绪接口，应用后直连同一地址超时。该集群已部署 Agentgateway、OpenSandbox、llm-d 模拟路由和监控组件。

[kind-hiroute.sh](../hack/local/kind-hiroute.sh) 指定 Docker 上下文 `colima-hiroute-k8s`，为该集群生成临时 kubeconfig。它要求已有 [gVisor RuntimeClass](../components/gvisor/manifests/runtimeclass.yaml)，且标记的工作节点已安装固定版本的 runsc、shim 和 gvisor-bin。实测节点使用 containerd 配置 v2，在 `plugins."io.containerd.grpc.v1.cri".containerd.runtimes.runsc` 下新增 `runtime_type = "io.containerd.runsc.v1"`，默认仍为 runc。重建 Kind 节点后需重新安装。

```sh
hack/local/kind-hiroute.sh check
# 使用 HiRoute 时设置 AIL_MODEL，使用 model.json 时不设置。
hack/local/kind-hiroute.sh render
```

`render` 输出适配后的网关和演示清单。同一脚本的 `bootstrap` 会创建 Local 命名空间和集群级 Gateway API CRD。随后在 `inference` 中提供专用 Secret `hiroute-api`，字段 `Authorization` 存放完整的 Bearer 请求头值。`deploy` 构建并导入镜像，使用 standard 存储类部署 Local。Kind 默认使用 `public.ecr.aws/docker/library/python:3.12-slim` 构建，可通过 `AIL_BASE_IMAGE` 覆盖。`load-image` 可通过 containerd 向各运行中的工作节点导入已构建的演示镜像。可选的 `release` 安装发布排障演示。`demo` 将公共监听器转发到本机回环地址的 8088 端口。Kind 入口跳过 PowerContext、Qwen 和 OrbStack 生命周期操作。

默认情况下，两个演示都通过 Agentgateway 访问 `http://hiroute-gateway.hiroute-validation.svc.cluster.local:8317/v1`。模型授权需支持流式 Chat Completions 和工具调用。发送提示词或发布证据前，先确认上游服务和数据使用规则。外部模型跳过预热及预检中的模型请求，实际任务仍可能计费。图片编辑单独配置。

如需临时直连兼容 OpenAI 的服务，在 Git 忽略的 `.out/kind/model.json` 中只设置 `baseURL` 和 `model` 两个字符串。地址应为服务的 HTTPS API 前缀，例如 `https://api.example.org/v1`。运行 `python3 hack/local/kind_hiroute.py secret-name` 查看该地址对应的 Secret 名称。在 `inference` 中以该名称提供 `Authorization` 字段。密钥不要写入 JSON。更换地址会切换 Secret 引用。显式设置 `AIL_MODEL` 会切回集群内的 HiRoute 和它的专用 Secret。重新部署后生效。

保持 `hack/local/kind-hiroute.sh demo` 运行，在另一个终端执行 `hack/local/kind-hiroute.sh verify`。它检查部署、网关和页面预检，报告发布演示的当前状态，不调用外部模型。共享集群中的网关入站策略允许演示应用访问，沙箱只能连代理端口，监控组件只能抓取指标。

2026-12-14，两个演示都经过集群内的 Agentgateway 调用临时上游，未经过 HiRoute。合成测试图由 Agent 一次完成，图片后端生成占位图。发布演示读取了 Deployment、Pod 和事件，沙箱确认就绪探针端口不匹配，控制台进入等待确认状态。沙箱代理检查分别得到 HTTP 200 和 403，直连被阻止。Prometheus 的 27 个目标均正常，Grafana 健康检查返回 HTTP 200。此次安装没有启用 Jaeger 和 PowerContext。节点拉取部分镜像超时后，在 Mac 上下载了指定版本的 arm64 镜像并导入节点，OpenSandbox 使用上游阿里云镜像源。

### 两个演示直连 HiRoute

在已有 Kind 实验环境中，`model hiroute` 将两个应用的模型请求直接发往 HiRoute 的 `/v1/chat/completions`。页面入口、MCP 鉴权、工具和沙箱出站仍由 Agentgateway 提供。应用不自动回退到其他模型。切换会重启两个控制台并重置进程内临时状态，已持久化的照片任务仍保留在演示数据卷中。

在 `demo` 命名空间准备专用 Secret `ail-hiroute-direct`，包含 Pod 可访问的 `baseURL`（以 `/v1` 结尾）、`model` 和完整的 `Authorization` 请求头值。Pod 的回环地址指向 Pod 自身。优先使用 HTTPS，HTTP 仅用于受信任的私有网络。只有两个控制台挂载该 Secret，更新密钥后需要重启控制台。切换结果保存在 Git 忽略的 `.out/kind/model-gateway`。

```sh
hack/local/kind-hiroute.sh model hiroute
hack/local/kind-hiroute.sh verify
# 恢复原先配置的 Agentgateway 模型路由
hack/local/kind-hiroute.sh model agentgateway
```

2026-12-14，HiRoute 对 Harness 的 `store: false` 返回 HTTP 400。直连模式仅省略该默认字段，实际留存行为取决于上游配置。一次合成照片任务和一次发布诊断共完成 7 次模型调用，Agentgateway 日志未出现模型请求。照片后端使用占位实现，发布诊断止于人工确认。预检本身跳过外部模型。

### 两个演示切换到 Pi

在 ARM64 Kind 实验环境中，确认两个演示均已安装且空闲后执行下列命令。切换会重新构建并重启两个控制台，重置进程内计数器和 WebSocket 状态，演示数据卷中的已持久化照片任务会保留。模型网关、MCP 路由、沙箱管理器和 checkout 工作负载保持不变。选择保存在 `.out/kind/harness`，新安装默认使用 DeepSeek Harness。

```sh
hack/local/kind-hiroute.sh harness pi
hack/local/kind-hiroute.sh verify
# 切回原来的运行时
hack/local/kind-hiroute.sh harness deepseek
```

客户端镜像增加 Node 24.19.0 和官方 Pi Agent Core、Pi AI 0.83.0。构建需要 npm 和 npm 仓库访问权限。[Pi 进程](../apps/demo/ail_demo/pi.mjs)管理对话和工具循环。[Python 适配器](../apps/demo/ail_demo/pi_runtime.py)保管凭据，从 Agentgateway 获取工具并校验每次调用的任务范围。Pi 不启用 CLI 工具，不继承父进程的环境变量，启动时不请求模型。两个演示的状态接口均返回 `harness`。构建后可执行 `node --test apps/demo/tests/test_pi.mjs`，用模拟的流式响应测试真实 Pi 运行时。

2026-12-14，Pi 通过 HiRoute、Agentgateway 和 OpenSandbox 加 gVisor 完成合成照片任务，图片后端使用占位实现。发布演示验证了探针端口不匹配，停在人工确认前。测试期间还观察到 HiRoute 流式响应中断。只读诊断对每条提示最多恢复一次，保留已完成的工具结果。额外的模型调用可能产生费用。照片流程不使用这项重试。最终测试中，一次诊断因连续两次断流失败。重新发起诊断后，Pi 从一次断流中恢复，未重复读取 Deployment，最终进入等待确认状态。

### 切换两个演示的沙箱管理器

2026-12-14，Kind 上验证了以下双向切换。先部署两个演示和 [Kubernetes Agent Sandbox v1.0.12](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12) 的扩展控制器，确保 gVisor 节点能使用同版本的 sandboxd 镜像。客户端镜像需要本机的 protoc 36.2、pip 和仓库实验使用的 ARM64 gRPC 依赖。默认 OpenSandbox 镜像不添加这些依赖。

```sh
hack/local/kind-hiroute.sh sandbox agent-sandbox
hack/local/kind-hiroute.sh verify
hack/local/kind-hiroute.sh sandbox opensandbox
```

切换时保持入口转发运行。该操作重建客户端镜像，重启两个控制台及沙箱 MCP 服务，重置进程内临时状态，演示数据卷中的已持久化照片任务会保留。先等任务结束。命令保留模型路由、网关鉴权和 checkout 探针配置。预热实例归各管理器回收，未被立即清理的实例最多保留 30 分钟。后续完整部署默认使用 OpenSandbox。

在 `ail-agent-sandbox` 命名空间中，两个控制台使用专用服务账号申请和回收 Claim。MCP 端只可按名称读取 Claim，且只接受照片任务的预定命令。沙箱不挂载服务账号令牌，只能通过 3128 端口出站。控制台显示当前后端，实测数据见[实验报告](../experiments/README.zh.md)。

2026-12-16 起，两个控制台都从 Kubernetes 创建响应的资源版本开始按名称监听 Claim。如果服务账号没有监听权限（HTTP 403），适配器会改用 GET 轮询，间隔从 200 毫秒逐步增加到 2 秒。MCP 服务仍只需要 GET 权限。即使同名 Claim 被重新创建，控制台也不会用原来的沙箱句柄操作新资源。

### 可选的 Kueue 准入

2026-12-17 增加的可选模式沿用照片和发布流程，沙箱后端使用 Kubernetes Agent Sandbox。先单独安装 [Kueue v0.21.2](https://github.com/kubernetes-sigs/kueue/releases/tag/v0.21.2)，启用 [Plain Pod 集成](https://kueue.sigs.k8s.io/docs/tasks/run/plain_pods/)。现有 Agent Sandbox 后端和 `ail-agent-sandbox` 命名空间需已就绪。

```sh
kubectl apply --server-side -f components/agent-sandbox/kueue.yaml
AIL_KUEUE_QUEUE=ail hack/local/kind-hiroute.sh sandbox agent-sandbox
```

示例 ClusterQueue 配额为 1,500m CPU、1 GiB 内存和 2 GiB 临时存储。CPU 和内存可容纳模板中一个 1 核、512 MiB 的沙箱及少量 RuntimeClass 开销。临时存储配额覆盖 GKE 可能为沙箱 Pod 注入的请求。设置配额时核对 Pod 的实际请求和 RuntimeClass 开销。LocalQueue 名为 `ail`，位于 `ail-agent-sandbox`。若使用已有队列，将 `AIL_KUEUE_QUEUE` 设为其名称。通过准入后，Pod 仍需节点有足够资源才能运行。

切换会创建独立的 `ail-kueue` 模板和零副本池，在 Pod 模板上添加队列标签。每个沙箱 Pod 对应一个独立的 Kueue Workload。两个控制台可列举 Pod 和 Workload 来观察准入，MCP 服务保留原有的 Claim GET 权限。此模式自动关闭应用预热，避免空闲的预备沙箱占用配额。

照片页面和发布排障时间线分别显示等待配额和启动沙箱。`AIL_KUEUE_WAIT_SECONDS` 限制配额等待时间，默认为 600 秒，允许 1–3,600 秒，空值使用默认值。通过准入后，沙箱有 360 秒完成启动。等待到期或取消时回收原 Claim。切换模型或 Harness 时保留队列和等待配置。显式清空队列即可关闭此模式：

```sh
AIL_KUEUE_QUEUE= hack/local/kind-hiroute.sh sandbox agent-sandbox
```

2026-12-17，在临时 ARM64 Kind v1.34.3 集群上用 Agent Sandbox v1.0.12、Kueue v0.21.2 和 gVisor 并发跑通两个演示，共用示例队列。照片流程返回有效的 1008 × 672 JPEG。发布流程等待配额后校验了探针端口错误，经确认后恢复为 1 个就绪副本、1 个就绪端点，checkout Service 返回 HTTP 200。两个沙箱都报告 gVisor 内核。Agentgateway 和 MCP 在集群内运行，语言模型使用本地 OpenAI 协议桩，图像后端使用占位实现。Claim、Pod 和 Workload 均已清理。

在 GKE amd64 上，GKE 为沙箱 Pod 注入了 `ephemeral-storage` 请求。ClusterQueue 缺少这项资源时，Kueue 报 `NoMatchingFlavor`。补齐示例配额后，第一个任务占用配额期间，第二个请求 1 核、512 MiB 的 Claim 对应 Pod 为 `SchedulingGated`。删除第一个 Claim 后，原第二个 Claim 在本轮用 10.305 秒达到 Ready。两个沙箱都以 UID 10001 在 gVisor 中成功执行 sandboxd 命令。测试创建的 Claim、Sandbox、Pod 和 Workload 均已清理。

2026-12-17，GKE 集群上的照片演示和只读发布排障启用了 Kueue，两者共用 LocalQueue `ail` 与零副本 `ail-kueue` 池。Plain Pod 准入仅匹配 `ail-agent-sandbox` 中带队列标签的 Pod。GKE 准入后沿用原有 360 秒启动时限，配额等待单独计 600 秒。验收时照片沙箱用占位图像后端生成有效 JPEG。发布控制台显示等待配额，照片沙箱释放配额后，原发布 Claim 继续执行，经真实模型诊断后进入待确认。

复测时把沙箱池保持在零副本，用只能容纳一个沙箱的配额提交两个常规请求。照片控制台默认串行处理应用队列，单独提交两张照片会先在应用侧等待。可以同时发起照片任务和发布诊断，验证共享沙箱配额。照片检查如需避免图像服务计费，使用占位后端。

## 安装发布演示

基础环境通过检查后，执行 `hack/local/release-demo.sh deploy`。刷新目录，打开 `/demos/release/`。脚本首次运行时创建带就绪故障的 checkout 工作负载，重复安装时保留已有 Deployment。

基础环境的检查覆盖所有命名空间的 Pod 就绪状态，checkout 故障尚未修复时，检查可能失败。再次运行 `make verify` 前，先在演示中修复 checkout。发布诊断和修复的验证步骤见[演示操作](demo.zh.md#kubernetes-发布故障排查)。

## make verify 检查内容

脚本检查固定版本的 K3s 节点、Pod 就绪状态、Gateway 配置、经 Agentgateway 访问本地模型、MCP 认证、沙箱创建和运行时、沙箱出站策略及拒绝指标。它还会运行一个示例照片任务，并在启用 Jaeger 时验证 span。profile 中独立的检查会各自报告状态。跳过的检查会打印原因。

## 从 macOS 访问 K3s

在仓库根目录运行。如果 PATH 中没有 `kubectl`，使用 `.out/bin/` 下已下载的固定版本。

```sh
export KUBECONFIG="$PWD/.out/local/kubeconfig"
kubectl get nodes -o wide
kubectl get pods -A
kubectl get gateways,httproutes -A
kubectl get events -A --sort-by=.lastTimestamp
```

使用 `orb -m ail-local` 进入虚拟机。在虚拟机内执行 `sudo systemctl status k3s --no-pager` 和 `sudo journalctl -u k3s -n 100 -f` 查看 K3s 的服务状态及近期日志。

## 使用本地模型

在运行实验的 Mac 上打开 [llama.cpp 聊天页面](http://127.0.0.1:8080/)。OpenAI 兼容客户端的 Base URL 可设为 `http://127.0.0.1:8080/v1`，模型填 `qwen3-4b`。本地服务监听回环地址，无需 API key。在仓库根目录执行 `hack/local/llama.sh status` 可检查状态，需要时用 `hack/local/llama.sh start` 启动。

```sh
curl -fsS http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-4b","messages":[{"role":"user","content":"用一句话解释 TTFT。"}],"max_tokens":64}' \
  | python3 -m json.tool
```

响应中的 `usage` 提供 token 计数，`timings.prompt_ms` 是预填充耗时，`timings.predicted_per_second` 是生成速率。要查看 SSE，可用 `curl -N` 并在请求里加上 `"stream":true` 和 `"stream_options":{"include_usage":true}`。用量事件在流的末尾返回。流式客户端从发出请求到收到第一个含模型输出的事件，测得 TTFT。

要通过 Agentgateway 请求模型，使用实验 kubeconfig 在另一个终端执行以下命令，然后将上面请求的端口改为 `18080`：

```sh
kubectl -n inference port-forward svc/inference-gateway 18080:80
```

## 追踪和指标

在任一[演示页面](demo.zh.md#agent-模型用量)打开 **Agent 模型用量**，可查看逐轮数据和任务合计，关闭追踪时也能使用。Agentgateway 向 Prometheus 暴露聚合直方图，包括 `agentgateway_gen_ai_client_token_usage` 和 `agentgateway_gen_ai_server_time_to_first_token`。开启 Jaeger 后，可按 trace ID 查看模型 span 的 `gen_ai.usage.input_tokens`、`gen_ai.usage.output_tokens` 等属性。llama.cpp 的 `/metrics` 是独立端点，启动时需要传入 `--metrics`。

使用实验环境的 kubeconfig，在不同终端运行端口转发：

```sh
kubectl -n tracing port-forward svc/jaeger 16686:16686
kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80
```

部署追踪后，Jaeger 页面位于 `http://127.0.0.1:16686/jaeger/`。受保护的实验入口也会在 `/jaeger/` 提供 Jaeger 页面，照片时间轴会为当前 trace 提供“在 Jaeger 中打开”入口。Grafana 位于 `http://127.0.0.1:3000`，安装发布演示后包含 **Release drill** 仪表盘。

演练、访问检查和实测记录见[运行手册](runbook.md)。
