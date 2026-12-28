---
title: runc 与 gVisor 的运行时开销
---

# runc 与 gVisor 的运行时开销

两轮 ARM64 Kind 实验中，gVisor 写入、读回并删除 256 个小文件的耗时都更长。OpenSandbox 下，原测和复跑的中位耗时分别为 runc 的 **2.87 倍和 1.68 倍**，Kubernetes Agent Sandbox 下分别为 **2.45 倍和 1.48 倍**。单个空闲 Pod 的工作集多了 **17–18 MiB**。在已就绪的沙箱中执行一条短 Python 命令，计入客户端往返后，原测多耗时约 **4–5 毫秒**，复跑多耗时约 **8–14 毫秒**。每组内存 SHA-256 计算的中位耗时差距都不到 2%。

冷启动结果随批次波动。两个请求并发时，原测中 gVisor 在两种管理器下的中位耗时都较低，复跑中只有 Agent Sandbox 保持这个方向。现有样本不足以证明 gVisor 有稳定的冷启动损耗。

本实验在每种管理器内切换运行时。[PR #30](https://github.com/rootsongjc/agentic-infra-lab/pull/30) 则固定使用 gVisor，对比两种管理器。两组实验分别采样。

[Local](local.zh.md) 继续默认使用 gVisor。runc 只执行固定的合成负载。四组出站检查结果一致，无法据此判断两种运行时的隔离能力相同。

## 12 月 14 日原始结果（太平洋时间）

在每种管理器内比较相邻两列。表中延迟和内存为中位数，CPU 为采样期间的平均值。客户端直接访问管理器，计时不含 MCP、模型或图片服务。

| 指标 | OpenSandbox runc | OpenSandbox gVisor | K8s Agent Sandbox runc | K8s Agent Sandbox gVisor |
| --- | ---: | ---: | ---: | ---: |
| 冷启动至首次命令完成（ms） | 2,169.8 | 2,193.6 | 2,068.4 | 2,073.8 |
| 预热至首次命令完成（ms） | 215.4 | 221.9 | 115.0 | 125.9 |
| 双并发时每次首次命令完成（ms） | 2,222.7 | 2,158.9 | 2,084.4 | 1,988.4 |
| 已就绪沙箱的短 Python 命令（ms） | 211.9 | 217.3 | 6.1 | 10.0 |
| SHA-256 计算（ms） | 87.69 | 88.67 | 86.42 | 87.68 |
| 256 轮 4 KiB 小文件读写和删除（ms） | 6.18 | 17.72 | 6.32 | 15.47 |
| 上传 / 下载 8 MiB（ms） | 32.84 / 13.75 | 51.56 / 14.80 | 7.17 / 5.76 | 7.93 / 5.75 |
| 上传测试图、规范化、取回（ms） | 268.3 | 303.6 | 58.4 | 96.5 |
| 请求删除至 Pod 对象消失（ms） | 935.7 | 732.4 | 4,749.9 | 4,644.0 |
| 单个空闲 Pod 工作集（MiB） | 6.26 | 24.33 | 8.21 | 25.33 |
| 空闲 CPU（毫核） | 0.09 | 0.39 | 0.41 | 4.19 |

## 12 月 24 日（UTC）Kind 端到端复跑

提交 `00a4745` 的[整合脚本](../experiments/runtime/run.sh)于 UTC 07:44:22 至 08:01:11 完整运行，耗时 16 分 49 秒。在共享 Colima 虚拟机上新建了双工作节点 Kind 集群，使用 Kubernetes v1.34.3 和 containerd 2.2.0。工作负载镜像重新构建，管理器和运行时版本保持不变。两轮样本分开统计。

[四组冒烟](../experiments/runtime/records/kind-20261224/smoke.jsonl)完成后，脚本记录了 [104 个不同的工作负载 Pod](../experiments/runtime/records/kind-20261224/kind.jsonl) 和 [12 次空闲采样](../experiments/runtime/records/kind-20261224/idle.jsonl)。12 次预热 Claim 全部命中已就绪 Pod，首条命令均未重试。48 张 JPEG 的摘要均与原测一致。四组出站、命令异常恢复和到期回收检查均通过。

| 中位数 | OpenSandbox runc | OpenSandbox gVisor | K8s Agent Sandbox runc | K8s Agent Sandbox gVisor |
| --- | ---: | ---: | ---: | ---: |
| 小文件循环（ms） | 19.69 | 32.97 | 13.43 | 19.94 |
| 短 Python 命令（ms） | 218.10 | 231.71 | 8.22 | 16.64 |
| 单个空闲 Pod 工作集（MiB） | 6.22 | 24.24 | 7.70 | 25.70 |
| SHA-256 计算（ms） | 93.98 | 93.16 | 92.86 | 92.47 |
| 冷启动至首次命令完成（ms） | 2,277.7 | 3,032.7 | 2,074.5 | 2,124.6 |
| 双并发时每次首次命令完成（ms） | 3,171.7 | 3,356.7 | 2,574.8 | 2,310.6 |

复跑时 OpenSandbox 冷启动中位数相差 755 毫秒。[配对检验](../experiments/runtime/paired.py)在 12 轮内分别交换运行时标签，枚举全部 4,096 种组合，比较中位数之差的绝对值。按表中管理器的顺序，原测冷启动双侧 p 值为 0.773 和 0.641，复跑为 0.115 和 0.641。实验交替安排运行顺序，因此该检验仅作敏感性分析。

计时结束后，脚本先删除 Server Pod，两个 Deployment 各补建了一个 Pod。最终清理完成，没有残留资源。现已改为先以前台级联方式删除 Deployment。另在 Kind 上用相同标签和轻量容器单独验证，修复前补建两个 Pod，修复后为零。

## 复核数据

在仓库根目录用 Python 3.11 或更高版本运行以下命令。只需标准库，无需集群或凭据。

```sh
python3 experiments/runtime/summarize.py
python3 experiments/runtime/summarize.py experiments/runtime/records/kind-20261224
python3 -m experiments.runtime.paired
python3 -m unittest experiments.runtime.test_runtime
```

配置生成器测试还需要 PyYAML，CI 已在同一工作流中安装该依赖。用下面的命令同时运行数据和配置测试，并检查 runner 的 Shell 语法。

```sh
python3 -m pip install pyyaml
python3 -m unittest experiments.runtime.test_runtime experiments.runtime.test_fixture
bash -n experiments/runtime/run.sh
```

原始[实验记录](../experiments/runtime/records/kind.jsonl)有 104 个不同的 Pod，已用别名替换 Pod 名称并移除批次标识。脚本检查四组的样本量、轮次、运行时、UID、镜像、输出哈希、预热命中、出站、异常恢复和到期时间。最后一列是 gVisor 减去 runc。四组首条命令均未重试。[空闲记录](../experiments/runtime/records/idle.jsonl)来自单独的采样。

## 原始样本的测量方法

- **时间和版本。** 2026-12-14（太平洋标准时间，UTC−08:00）在 OpenSandbox 1.2.1 和 Kubernetes Agent Sandbox v1.0.12 下采样。空闲记录使用 UTC，时间为 2026-12-15 02:21–02:24，对应当地 12 月 14 日 18:21–18:24。
- **控制条件。** Apple M4 Pro，Colima 6 核、12 GiB，Kind 集群运行 Kubernetes v1.34.3。每个沙箱使用同一主容器镜像、UID 10001、1 CPU 和 512 MiB，不挂载服务账号令牌或宿主机目录。核对 Pod 配置和内核，runc 1.2.9 返回 `6.8.0-117-generic`，runsc release-20261123.1 返回 `4.19.0-gvisor`。
- **分配和回收。** 每组用已缓存镜像冷启动 12 次、预热 6 次、双并发 3 批，每轮交换两个运行时的先后顺序。首条命令从请求开始计到 Python 返回内核版本和 UID。双并发按每个请求计时。删除后每 100 毫秒轮询 Kubernetes API，Pod 对象消失的时间不能代表主机资源已完全释放。
- **管理器差异。** OpenSandbox 在另一台工作节点运行两个临时 Server，共用控制器，经 Server Proxy 访问 execd。预热计时从取用已就绪实例开始。Agent Sandbox 分别使用两个模板和预热池，计时包含申请 Claim，12 次均确认命中预热 Pod。客户端通过 gRPC 和 REST 直连 sandboxd。跨管理器的差异还包含通信路径和就绪探针的开销。
- **工作负载。** 每次冷启动后另执行 5 次短 Python 命令，往返校验 1 和 8 MiB 文件，再上传 2048 × 1536 合成图、执行 [normalize](../apps/demo/sandbox/normalize.py) 并取回图片。48 张输出均为 1536 × 1152 的 JPEG，SHA-256 相同。只有哈希和小文件循环在沙箱内计时，其余延迟由客户端计时。
- **空闲开销。** 在每个管理器内同时保留两种运行时各一个空闲 Pod。每隔约 10 秒读取一次 kubelet，共 6 次，按时间戳去重。CPU 按 38 至 60 秒内的累计用量差计算。结果不含管理服务和整台虚拟机的开销。
- **功能检查。** 每组各测一次。代理放行和拒绝分别返回 200 和 403，直连客户端可达的集群内服务超时，命令以 17 退出后可以继续执行。60 秒 TTL 的 Pod 在请求发出后 60.7 至 61.9 秒消失。没有测试恶意负载、节点故障或高并发上限。

## 单独复跑沙箱内的两项测量

在待测沙箱的可写工作目录中运行 [probe.py](../experiments/runtime/probe.py)。脚本在临时子目录生成同样的 8 MiB 数据，读取一次后在内存中做 32 次 SHA-256，再执行 256 轮 4 KiB 文件写入、读回和删除。数据准备和清理不计时。脚本输出两个耗时和数据摘要。

```sh
python3 probe.py
```

这条命令只测当前环境。

## 在已有的 Kind 集群复跑

原始数据来自十个独立批次和单独的空闲采样。12 月 24 日复跑使用下方的整合脚本，可以独立于 PR #30 运行。

使用专用的双工作节点 ARM64 Kind 实验集群，配置 IPv4 和能执行 NetworkPolicy 的 CNI。runc 只运行脚本内置的合成负载。请先准备好以下环境。

- 两个工作节点默认使用 runc。安装 gVisor 和 [RuntimeClass](../components/gvisor/manifests/runtimeclass.yaml)，仅给一个工作节点打上 `agentic-infra-lab/gvisor=true` 标签。把从 `apps/demo` 构建的 `docker.io/library/ail-demo:dev` 导入该节点，预先缓存 execd 和 sandboxd 镜像。两个临时 OpenSandbox Server 在另一个工作节点运行。
- 安装 OpenSandbox 1.2.1（BatchSandbox）和[启用扩展的 Agent Sandbox v1.0.12](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12)，各运行一个控制器。保留 `opensandbox-system` 中的 `opensandbox-server`、同名服务账号和 `opensandbox-api-key` Secret，以及 `opensandbox` 中的 [sandbox-isolation 策略](../components/opensandbox/manifests/sandbox-network-policy.yaml)。
- 创建空的 `ail-compare` 命名空间。配置 [Agentgateway 出站路由](../components/agentgateway/manifests/sandbox-egress.yaml)，允许 `opensandbox` 和 `ail-compare` 访问 `inference/inference-gateway` 的 TCP 3128 端口。脚本保留已有网关策略。
- 在宿主机使用该集群对应的 Docker 上下文，准备 kind、kubectl、Python 3.11+、pip、PyYAML、curl、tar 和 protoc 36.2。kubectl 需要能管理临时资源并经节点代理读取 kubelet 统计。宿主机从 GitHub 和 PyPI 下载并校验客户端文件，只有临时客户端 Pod 会安装 gRPC 依赖。

把 `my-lab` 换成实验集群名。第一条命令在四种组合下各跑一次工作负载。第二条命令还会采集全部记录并复算结果。

```sh
KIND_CLUSTER=my-lab experiments/runtime/run.sh --smoke
KIND_CLUSTER=my-lab experiments/runtime/run.sh
```

新记录保存在 `.out/runtime-run.*/`。发布前请将 Pod 名替换为别名。客户端在每次请求 OpenSandbox 创建沙箱前登记唯一的 `ail.request`，成功后注销。退出时，脚本先禁止新登记，将未确认的请求 ID 保存到 `pending.txt`，再停止客户端。查到匹配的 BatchSandbox 后，脚本将请求 ID 写入 `committed.txt`。空列表无法排除迟到的创建请求。若查询失败或轮询 90 秒后仍有未确认的请求或残留资源，脚本以非零状态退出，保留其余临时资源供检查。操作者需要在 `opensandbox` 中列出和删除 BatchSandbox、列出 Pod 的权限。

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

最后一次查询成功且没有 BatchSandbox 和 Pod 后，再按 `ail.run=$run` 清理剩余实验资源。在此之前保留两个临时 OpenSandbox Server。
