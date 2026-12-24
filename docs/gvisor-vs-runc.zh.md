---
title: runc 与 gVisor 的运行时开销
---

# runc 与 gVisor 的运行时开销

在同一台 ARM64 工作节点上，gVisor 与 runc 的差异在小文件操作中最明显。连续 256 次写入、读回并删除 4 KiB 文件，gVisor 的中位耗时在 OpenSandbox 下为 runc 的 **2.87 倍**，在 Kubernetes Agent Sandbox 下为 **2.45 倍**。已就绪沙箱执行一条短 Python 命令的中位耗时分别多了 **5.4 和 3.8 毫秒**，单个空闲 Pod 的工作集多了约 **18 和 17 MiB**。两种运行时在内存中计算 SHA-256 的耗时相近，差距不到 2%。

这批样本没有显示出稳定的冷启动差异。每组 12 次单请求冷启动中，gVisor 的中位耗时略高。改为两个请求并发时，两种管理器下的中位耗时都更低。短命令耗时包含客户端与管理器或 sandboxd 之间的通信。

本实验在每种管理器内切换运行时。[PR #30](https://github.com/rootsongjc/agentic-infra-lab/pull/30) 则固定使用 gVisor，对比两种管理器。两组实验分别采样。

[Local](local.zh.md) 继续默认使用 gVisor。runc 只执行固定的合成负载。四组出站检查结果一致，无法据此判断两种运行时的隔离能力相同。

## 测量结果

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

## 复核数据

在仓库根目录用 Python 3.11 或更高版本运行以下命令。只需标准库，无需集群或凭据。

```sh
python3 experiments/runtime/summarize.py
python3 -m unittest experiments.runtime.test_runtime
```

[实验记录](../experiments/runtime/records/kind.jsonl)有 104 个不同的 Pod，已用别名替换 Pod 名称并移除批次标识。脚本检查四组的样本量、轮次、运行时、UID、镜像、输出哈希、预热命中、出站、异常恢复和到期时间。最后一列是 gVisor 减去 runc。四组首条命令均未重试。[空闲记录](../experiments/runtime/records/idle.jsonl)来自单独的采样。

## 如何测量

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

**验证范围。** 表格来自分开运行的十个批次（每个管理器五种场景），空闲数据单独采集。下方的[整合脚本](../experiments/runtime/run.sh)尚未在真实集群端到端跑完。它可以独立于 PR #30 运行。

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

脚本会创建临时客户端、RBAC、网络策略、沙箱模板、预热池和两个临时 Server。退出时按本轮的 `ail.run` 标签清理。若被强制中断，请按打印的标签检查残留资源。新数据保存在 `.out/runtime-run.*/` 中的 `kind.jsonl` 和 `idle.jsonl`，发布前要把真实 Pod 名替换成别名。
