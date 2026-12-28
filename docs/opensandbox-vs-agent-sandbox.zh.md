---
title: OpenSandbox 与 Kubernetes Agent Sandbox
---

# OpenSandbox 与 Kubernetes Agent Sandbox

第一张表的数据来自分批执行的 ARM64 实验。仓库中的 ARM64 参数化脚本只通过了离线检查，另一个为 AMD64 适配的副本在真实 Kind 集群上完整跑通。

2026-12-14，在同一台 ARM64 工作节点上对比 OpenSandbox 1.2.1 和 Kubernetes Agent Sandbox v1.0.12。两条路径的冷启动耗时区间有重叠。沙箱就绪后，Agent Sandbox 路径执行短命令和传输文件更快。删除沙箱时，OpenSandbox 的 Pod 更早从 Kubernetes API 消失。Local 继续使用 OpenSandbox。

## ARM64 测量结果

以下为中位数，单位为毫秒。每列样本量相同。冷启动指镜像已缓存、新建沙箱。首次可用从请求发出计到 Python 进程成功返回内核版本和 UID。

| 指标 | 每侧样本 | OpenSandbox | Kubernetes Agent Sandbox |
| --- | ---: | ---: | ---: |
| 冷启动至管理器就绪 | 12 | 1,988 | 2,044 |
| 冷启动至首次命令完成 | 12 | 2,231 | 2,097 |
| 预热后首次命令完成 | 8 | 223 | 125 |
| 两个并发请求各自首次命令完成 | 4 批 × 2 | 2,191 | 2,040 |
| 已就绪沙箱执行短 Python 命令 | 12 × 5 | 237.5 | 25.8 |
| 上传 / 下载 1 MiB | 12 | 21.1 / 10.7 | 8.0 / 7.3 |
| 上传 / 下载 8 MiB | 12 | 73.1 / 31.3 | 22.8 / 12.1 |
| 上传测试图、执行 normalize、取回结果 | 12 | 392.7 | 156.6 |
| 删除请求得到确认 | 12 | 12.2 | 4.3 |
| 删除请求至 Pod 对象消失 | 12 | 802 | 4,617 |

- **启动和执行。** 冷启动首次命令耗时范围分别为 2.18–2.87 秒和 2.01–3.18 秒，区间有重叠。命令执行中位数相差约 9.2 倍。OpenSandbox 使用 SDK 经 server 代理到 execd，另一侧用 Claim 后直连 sandboxd 的 gRPC 和 REST。结果包含客户端、传输和执行服务的开销，无法单独归因于控制器。
- **预热。** OpenSandbox 模仿本仓库的应用提前持有一个就绪实例，计时从取用开始。另一侧从请求 Claim 开始，计入分配开销。8 次均核对到预先就绪的 Pod。测试不含提前创建和补池成本，也没有测试 OpenSandbox 的其他池化实现。
- **回收。** 从删除发起到 Kubernetes API 查不到 Pod，每 100 毫秒检查一次。两边删除确认都很快。若必须等 Pod 释放后才能继续，Kubernetes Agent Sandbox 的额外等待值得单独排查。该指标没有测量磁盘或内存实际释放的时刻。
- **隔离与失败处理。** 两侧的允许目标均返回 200，拒绝目标返回 403，绕过代理直接访问客户端可达的集群内测试服务均超时。命令返回 17 后仍可执行下一条命令。改用 60 秒，两边的 Pod 分别在 60.52 秒和 61.55 秒消失。网络、失败和 TTL 各为单次功能验证。
- **空闲开销。** 同时保持两侧各一个空闲沙箱，读取 kubelet 6 次，按时间戳去重。工作集内存中位数分别为 23.72 和 25.52 MiB。约 50 秒的 CPU 累计差值折算为 0.35 和 5.62 毫核。后者每秒执行一次 HTTP 就绪探针。OpenSandbox 控制器和 server 的工作集分别为 29.32 和 121.61 MiB，另一侧控制器为 21.67 MiB。没有计入共享 Kubernetes、客户端、MCP 或路由服务，短时读数不宜外推容量。

## ARM64 控制条件和范围

Apple M4 Pro、Colima 6 核 / 12 GiB、Kind 集群（Kubernetes v1.34.3）。同一 ARM64 Worker、gVisor、UID 10001、1 CPU / 512 MiB，主容器镜像 ID 全部一致。每侧先做一次不计分的冒烟测试。冷启动、预热和并发测试逐轮交换两侧的执行顺序。24 张 2048 × 1536 合成测试图都得到相同 SHA-256 的 1536 × 1152 JPEG。两侧均使用只允许代理出站的 NetworkPolicy。通过独立命名空间、init 容器注入 sandboxd 和受限的临时客户端进行比较。没有调用模型或付费图片服务，未切换演示的 MCP 服务。并发只测到 2，不代表吞吐上限。

## AMD64 端到端验证

2026-12-24，在一台与其他负载共享的 2 vCPU、8 GiB Linux AMD64 主机上，用 Kind v0.31.0 创建独立集群。集群运行 Kubernetes v1.34.3、gVisor release-20261123.1 和 Calico v3.31.3，只有一个工作节点。两侧沙箱各限 1 CPU、512 MiB，使用相同的镜像和 UID 10001。宿主资源与 ARM64 实验不同，两组数据分别统计。

以提交 `af340bc2` 为基准，临时副本只改了 `run.sh` 的架构检查、`prepare.py` 的 wheel 目标平台和 `versions.yaml` 中两个 x86_64 wheel 的文件名与 SHA-256。工作负载、资源清单、采样次数和汇总断言均保持不变。

本轮使用的 [AMD64 补丁](../experiments/sandbox/records/amd64-20261224/amd64.patch)和[输入校验清单](../experiments/sandbox/records/amd64-20261224/inputs.sha256)已随数据归档。将补丁应用到 `af340bc2c93c21e66494c6c588d647bf5a654264` 后，七个输入文件的摘要全部与实跑清单一致。固定依赖文件为 `grpcio-1.83.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` 和 `protobuf-7.36.2-cp310-abi3-manylinux2014_x86_64.whl`。补丁和[含哈希的依赖清单](../experiments/sandbox/records/amd64-20261224/amd64-requirements.txt)记录了对应摘要。

在仓库根目录创建独立检出并校验输入，即可查看当时的完整配置。以下命令不会运行实验。

```sh
git fetch origin refs/pull/30/head
git worktree add --detach .out/sandbox-amd64 af340bc2c93c21e66494c6c588d647bf5a654264
git -C .out/sandbox-amd64 apply "$PWD/experiments/sandbox/records/amd64-20261224/amd64.patch"
(cd .out/sandbox-amd64 && sha256sum -c ../../experiments/sandbox/records/amd64-20261224/inputs.sha256)
```

补丁还原实测基线。当前脚本的清理和离线校验已包含后续评审修复。复核归档数据时使用当前汇总脚本。

首次冒烟测试因工作节点缺少 gVisor 的 `gvisor_sentry` 而失败。补齐同版本的 `gvisor-bin/` 文件后，从头执行完整脚本，退出码为 0。两条冒烟记录不计分。60 个不同的 Pod 完成了冷启动、预热、双并发、出站、命令失败恢复和到期回收测试。24 张冷启动输出图片的 SHA-256 一致，8 次预热 Claim 全部命中，另采集了 6 次空闲快照。清理后没有遗留本轮的临时资源。

AMD64 上的冷启动首次命令耗时区间也有重叠，分别为 3.75–5.85 秒和 3.29–5.27 秒。下表列出中位数，单位为毫秒，指标定义与 ARM64 表相同。

| 指标 | 每侧样本 | OpenSandbox | Kubernetes Agent Sandbox |
| --- | ---: | ---: | ---: |
| 冷启动至首次命令完成 | 12 | 4,594.52 | 4,457.34 |
| 已就绪沙箱执行短 Python 命令 | 12 × 5 | 358.23 | 105.31 |
| 上传测试图、执行 normalize、取回结果 | 12 | 1,117.68 | 771.41 |
| 删除请求至 Pod 对象消失 | 12 | 2,160.01 | 4,574.47 |

## 离线复核

在仓库根目录运行以下命令。只需 Python 3.11+ 标准库。脚本检查样本数、镜像、由 64 个十六进制字符组成的图片 SHA-256 摘要、预热命中、出站、失败恢复和到期时间，打印中位数和范围。TTL 样本必须是有限数值，耗时至少 59 秒且小于 195 秒。下界允许 Claim 到期时间按秒取整，上界覆盖首次命令最多 85 秒及之后等待 Pod 消失最多 110 秒。

```sh
python3 experiments/sandbox/summarize.py
python3 experiments/sandbox/summarize.py experiments/sandbox/records/amd64-20261224
python3 -m unittest experiments.sandbox.test_summarize
bash -n experiments/sandbox/run.sh
```

第一条命令读取 `experiments/sandbox/records/` 下的 ARM64 记录，第二条读取独立的 AMD64 子目录。每组的 `samples.jsonl` 含 60 条脱敏记录，以别名替换 Pod 名称。`idle.jsonl` 含 6 次空闲采样。AMD64 的 `smoke.jsonl` 单独保留。

## 在已有 ARM64 Kind 集群复跑

**验证范围**　以下命令使用仓库中的 ARM64 参数化脚本，尚未在真实集群上端到端执行。原始 ARM64 数据来自分批实验，早期的合并脚本只做过集群冒烟测试。完整复跑使用了上文的 AMD64 适配副本。

这项实验需要专用的 ARM64 Kind 集群。脚本不安装集群或控制器，也不会切换演示后端。先准备以下环境。

- 集群启用 IPv4 和能执行 NetworkPolicy 的 CNI。安装完整的 gVisor 运行时（含 `gvisor-bin/` 配套文件），按仓库配置部署 gVisor RuntimeClass，只给一台工作节点打上 `agentic-infra-lab/gvisor=true` 标签。预先导入由 `apps/demo` 构建的 `docker.io/library/ail-demo:dev`，缓存 execd 和 sandboxd 镜像。
- 使用 Local 的 OpenSandbox gVisor 配置、`opensandbox-system` 下的 `opensandbox-api-key` Secret、`opensandbox` 下的 `sandbox-isolation` 策略和 Agentgateway 出站路由。网关入站策略需允许 `opensandbox` 和 `ail-compare` 访问 TCP 3128。脚本不修改网关策略。
- 安装 [Agent Sandbox v1.0.12 及扩展](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12)，准备空的 `ail-compare` 命名空间。每个控制器和 OpenSandbox Server 各运行一个副本。主机上的 kubectl 需要有权创建和删除临时资源，并通过节点代理读取 kubelet 统计。
- 主机需有 kind、kubectl、Python 3.11+、pip、PyYAML、curl、tar 和 protoc 36.2。主机从 GitHub 和 PyPI 下载并校验客户端文件，gRPC 依赖只装在临时客户端 Pod 中。

将 `my-lab` 换成目标集群名称，使用该集群所在的 Docker 上下文。以下命令会在集群中创建临时资源。

```sh
KIND_CLUSTER=my-lab experiments/sandbox/run.sh --smoke
KIND_CLUSTER=my-lab experiments/sandbox/run.sh
```

输出写入 `.out/sandbox-run.*`。客户端在每次请求 OpenSandbox 创建沙箱前登记唯一的 `ail.request`，成功后注销。退出时，脚本先禁止新登记，将未确认的请求 ID 保存到 `pending.txt`，再停止客户端。查到匹配的 BatchSandbox 后，脚本将请求 ID 写入 `committed.txt`。空列表无法排除迟到的创建请求。若查询失败或轮询 90 秒后仍有未确认的请求或残留资源，脚本以非零状态退出，保留其余临时资源供检查。操作者需要在 `opensandbox` 中列出和删除 BatchSandbox、列出 Pod 的权限。

若强制终止导致退出清理未执行，先切回同一个 Kind 上下文，将 `run` 设为脚本打印的 `ail.run=` 后面的完整值。停止客户端前，先冻结登记并保存输出。完整快照以 `END` 结尾。若脚本已停止客户端，则使用它保存的快照。

```sh
kubectl -n opensandbox-system exec ail-compare -- python /tmp/track_creates.py "${run:?}"
```

仅在快照完整时继续。停止本轮客户端，检查请求标签。

```sh
kubectl -n opensandbox-system delete pod -l "ail.run=${run:?},app=ail-compare"
kubectl -n opensandbox get batchsandboxes.sandbox.opensandbox.io -l "ail.owner=${run:?}" -L ail.request
```

删除其他资源前，逐一核对快照中的 ID。每个 ID 都应有对应的 BatchSandbox、本轮 `committed.txt` 记录或明确的服务端处理结果。缺少证据时，保留现场继续排查。

```sh
kubectl -n opensandbox delete batchsandboxes.sandbox.opensandbox.io -l "ail.owner=${run:?}" --cascade=foreground --timeout=90s
kubectl -n opensandbox get batchsandboxes.sandbox.opensandbox.io,pods -l "ail.owner=${run:?}"
```

最后一次查询成功且没有 BatchSandbox 和 Pod 后，再按 `ail.run=$run` 清理剩余实验资源。
