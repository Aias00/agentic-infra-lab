---
title: 实验设计
---

# 实验设计

## OpenSandbox 与 Kubernetes Agent Sandbox

2026-12-14，在同一台 ARM64 工作节点上对比 OpenSandbox 1.2.1 和 Kubernetes Agent Sandbox v1.0.12。两条路径的冷启动耗时区间有重叠。沙箱就绪后，Agent Sandbox 路径执行短命令和传输文件更快。删除沙箱时，OpenSandbox 的 Pod 更早从 Kubernetes API 消失。Local 继续使用 OpenSandbox。

### 结果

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

### 控制条件和范围

Apple M4 Pro、Colima 6 核 / 12 GiB、Kind 集群（Kubernetes v1.34.3）。同一 ARM64 Worker、gVisor、UID 10001、1 CPU / 512 MiB，主容器镜像 ID 全部一致。每侧先做一次不计分的冒烟测试。冷启动、预热和并发测试逐轮交换两侧的执行顺序。24 张 2048 × 1536 合成测试图都得到相同 SHA-256 的 1536 × 1152 JPEG。两侧均使用只允许代理出站的 NetworkPolicy。通过独立命名空间、init 容器注入 sandboxd 和受限的临时客户端进行比较。没有调用模型或付费图片服务，未切换演示的 MCP 服务。并发只测到 2，不代表吞吐上限。

### 离线复核

在仓库根目录运行以下命令。只需 Python 3.11+ 标准库。脚本检查样本数、镜像、图片哈希、预热命中、出站和失败恢复结果，打印中位数和范围。

```sh
python3 experiments/sandbox/summarize.py
```

记录在 `experiments/sandbox/records/`。其中 `samples.jsonl` 的 60 条记录已去除批次标识，并以别名替换 Pod 名称。`idle.jsonl` 保存独立的空闲采样。原始实验分批执行，合并脚本的早期版本做过冒烟测试。

### 在已有 Kind 集群复跑

这项实验需要专用的 ARM64 Kind 集群。脚本不安装集群或控制器，也不会切换演示后端。先准备以下环境。

- 集群启用 IPv4 和能执行 NetworkPolicy 的 CNI。按仓库配置部署 gVisor RuntimeClass，只给一台工作节点打上 `agentic-infra-lab/gvisor=true` 标签。预先导入由 `apps/demo` 构建的 `docker.io/library/ail-demo:dev`，缓存 execd 和 sandboxd 镜像。
- 使用 Local 的 OpenSandbox gVisor 配置、`opensandbox-system` 下的 `opensandbox-api-key` Secret、`opensandbox` 下的 `sandbox-isolation` 策略和 Agentgateway 出站路由。网关入站策略需允许 `opensandbox` 和 `ail-compare` 访问 TCP 3128。脚本不修改网关策略。
- 安装 [Agent Sandbox v1.0.12 及扩展](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12)，准备空的 `ail-compare` 命名空间。每个控制器和 OpenSandbox Server 各运行一个副本。主机上的 kubectl 需要有权创建和删除临时资源，并通过节点代理读取 kubelet 统计。
- 主机需有 kind、kubectl、Python 3.11+、pip、PyYAML、curl、tar 和 protoc 36.2。主机从 GitHub 和 PyPI 下载并校验客户端文件，gRPC 依赖只装在临时客户端 Pod 中。

将 `my-lab` 换成目标集群名称，使用该集群所在的 Docker 上下文。以下命令会在集群中创建临时资源。

```sh
KIND_CLUSTER=my-lab experiments/sandbox/run.sh --smoke
KIND_CLUSTER=my-lab experiments/sandbox/run.sh
```

输出写入 `.out/sandbox-run.*`。退出时脚本清理本次实验的临时资源，保留命名空间、控制器和 CRD。若进程被强制终止，请按脚本打印的 `ail.run` 标签检查残留资源。

实验状态见[未来计划](../docs/roadmap.md)。早期实验设计可用 `git show 30c5890:experiments/README.zh.md` 查阅。
