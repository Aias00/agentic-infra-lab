---
title: 实验设计
---

# 实验设计

## Python SDK 共享 Claim Watch

在 GKE 的 Agent Sandbox v1.0.12 和 gVisor 环境中，**同时等待 100 个不同名称时，官方 SDK 占用 100 条客户端连接，共享 Watch 占用 1 条**。两组都将全部 100 个真实 Claim 解析到了预期的同名 Sandbox。等待结束后两组观测到的 Watch 连接都已释放。本轮数据支持连接池容量受限的判断，未见连接泄漏。

实验使用上游 [Python 异步等待实现](https://github.com/kubernetes-sigs/agent-sandbox/blob/6176a8f8c0fde7de8af4ecfa6d4284e4cd96e031/clients/python/agentic-sandbox-client/k8s_agent_sandbox/async_k8s_helper.py#L179-L265)，并用相同 Kubernetes 客户端库实现共享原型。两组各自使用独立 ApiClient，经本机 kubectl 代理观察相同对象。官方 SDK 按名称过滤。共享原型每批先列举一次，从返回的列表版本开始按唯一批次标签监听，再按名称将结果分发给各等待任务。

**分批创建实验，太平洋时间 2026-12-16。** 先为 100 个不同名称启动等待，官方 SDK 从 resourceVersion 0 开始，此时尚无 UID。随后每次最多创建 3 个 Claim，核对绑定并清理后再创建下一批。实验验证了 100 个并发等待，未同时启动 100 个 Pod。独立组发起 100 次 Watch。共享组发起 1 次 LIST 和先后 3 次 Watch，单条流超时设为 240 秒。峰值 Watch 连接减少 99%，观察请求减少 96%。不计创建、清理和核验操作。两组流的超时设置不同，会影响累计请求数。共享减独立的配对耗时差中位数为 −0.62 毫秒，绝对差的 P95 为 4.26 毫秒，有一次共享组晚了 240.56 毫秒。中位差不足 1 毫秒，不能据此断言能加快就绪。

**创建后等待。** 另做常规对照，等每批 POST 全部返回后再开始计时，官方 SDK 使用每个 Claim 的 UID 和资源版本。单个 Claim 时官方 SDK 用 1 次请求，共享原型用 2 次。四批三并发累计分别为 12 和 8 次请求，12 个结果全部匹配，两组等待时间中位数均为 4.933 秒。另取一批，主动断开客户端全部 4 条 Watch 连接并延迟重连 10 秒。独立查询显示断开前 0/3 就绪，恢复连接前 3/3 已就绪。两组重连后都找回了 3 个结果。实测没有强制服务端版本过期。[实测记录](agent_sandbox/records/sdk-watch.jsonl)每对耗时按官方 SDK、共享原型排列。分批创建组计时包含创建，第一组还包含 Watch 建连，因此该组仅比较配对差值。

**连接池对照。** [本机回环实验](agent_sandbox/sdk_pool.py)使用合成 Watch 响应，等所有流建立后，通过同一个 SDK 客户端发出一条普通 Claim GET，约 500 毫秒后释放 Watch。kubernetes-asyncio 36.1.0 默认连接池上限为 100。100 条独立 Watch 占满连接池后，3 次 GET 都在释放之后才抵达服务端，耗时中位数 532.42 毫秒。99 条独立 Watch 时为 1.11 毫秒，100 条独立 Watch 且上限增至 101 时为 1.16 毫秒，100 个名称共享一条 Watch 时为 1.23 毫秒。三个对照组各 3 次都能在释放前到达。实验隔离了客户端排队的影响，人工设置的等待时长不能当作 GKE 响应时间。[回环记录](agent_sandbox/records/sdk-pool.jsonl)

[共享原型](agent_sandbox/sdk_watch.py)只覆盖预先确定的一批带标签的 v1beta1 Claim 的成功路径。它按名称分发事件，核对 UID，断流后从上次资源版本续接，遇到 410 重新列举。它尚未覆盖 SDK 的所有失败处理和单个等待任务取消的语义。在整批完成前，共享流还会收到已就绪 Claim 的后续事件。连接数只统计客户端到本机代理这一段，未测上游 HTTP/2 连接数或 API Server CPU。本次未改演示配置、权限和 SDK 源码。

从仓库根目录运行。[离线统计](agent_sandbox/summarize_sdk.py)仅依赖 Python。最后两条命令使用 GKE，可能触发扩容，需要实验集群上下文、现有 ail gVisor 模板、管理临时资源和列举及监听 Claim 的权限。每次创建独立零副本池，沿用前一项实验的较小资源请求，结束后清理自身资源。没有模型调用。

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

## 在 GKE 上等待 SandboxClaim 就绪

2026-12-16（太平洋时间），对同一批 15 个 Claim，**Watch 发起 15 次等待请求，固定轮询发起 378 次**。主实验中 Watch 每次都最先看到就绪，固定轮询落后的中位数为 228 毫秒。首次[冷启动事件](agent_sandbox/records/claim-first-events.json)显示，从 Pod 触发扩容到调度成功约 111 秒。换等待策略很难缩短这部分时间。

| [主实验](agent_sandbox/records/claim-wait.jsonl) | 固定 200 毫秒 | 指数退避 | Watch |
| --- | ---: | ---: | ---: |
| 首个 Claim，gVisor 节点从零扩容，等待请求数 | 247 | 61 | 1 |
| 后续单个创建 5 次，等待请求数 | 39 | 24 | 5 |
| 3 批、每批并发创建 3 个，等待请求数 | 92 | 52 | 9 |
| 等待请求总数 | 378 | 137 | 15 |
| 解码后响应正文总字节数，不含事件流换行符 | 646,893 | 235,606 | 145,808 |
| 所有 Claim 相对最早观察者的延迟中位数 | 228 毫秒 | 1,010 毫秒 | 0 毫秒 |
| 并发组相对最早观察者的延迟中位数 | 228 毫秒 | 1,555 毫秒 | 0 毫秒 |

[实验脚本](agent_sandbox/claim_wait.py)在每次 POST 成功返回后同时启动三种观察者，轮换启动顺序。三者通过本机 kubectl 代理连接 GKE，复用同一个 HTTPX 连接池，等待上限 360 秒。均要求原 UID、Ready=True 且已有 Pod IP。固定轮询每次未就绪的 GET 返回后等 200 毫秒。指数退避从同样的间隔开始逐次翻倍，最多 2 秒。Watch 按名称筛选，从创建响应的 resourceVersion 开始监听。15 条流共收到 88 个事件，没有重连。请求计数排除共用的创建、清理和核验操作。每条 Watch 持有连接直到就绪，不能用请求数直接推算 API Server 的 CPU 开销。计时包含本机到集群的网络耗时，使用同一个单调时钟，以每个 Claim 最先被发现就绪的时间为基准，无法得出精确的服务端状态切换时刻。

单个创建使用实验环境原有的零副本预热池，运行 Agent Sandbox v1.0.12 和 gVisor。创建响应返回后，Watch 在 133.660 秒时观察到首个 Claim 就绪，后续单个创建的中位数为 2.643 秒。并发组使用独立零副本池和相同的 sandboxd，CPU 请求从 1 核降到 250m，申请 512 MiB 内存和 128 MiB 临时存储，移除了代理环境变量。应在各组内部比较等待策略。线上适配器在集群内运行，每次 API 调用会新建客户端，实际请求数和延迟可能不同。

三种观察者读到的资源版本有差异。[独立复核](agent_sandbox/records/claim-confirm.jsonl)另外做了两次单个创建和一批三并发。5 个 Claim 的完整状态、Ready 切换时间、绑定的 Sandbox 和 Pod 地址在三种读法下均一致。强制要求版本号相等会误判。实测没有遇到断流或版本过期，离线测试覆盖了续接、HTTP 410 和事件流错误码 410 的恢复。

在仓库根目录使用 Python 3.11 以上版本和 HTTPX 运行统计和测试。最后两条实测命令会创建临时资源，可能触发节点扩容，需要有 Claim watch 权限的 kubectl 上下文、现成的 ail 模板和预热池，以及管理测试资源的权限。演示应用的 Role 缺少 watch 权限。本次未改权限或应用行为，已清理测试资源，没有调用模型。

```sh
python3 -m experiments.agent_sandbox.summarize_wait
python3 -m unittest discover -s experiments/agent_sandbox
python3 -m experiments.agent_sandbox.claim_wait --live --context "$LAB_CONTEXT"
python3 -m experiments.agent_sandbox.claim_wait --live --context "$LAB_CONTEXT" --singles 2 --batches 1
```

## Kubernetes Agent Sandbox 输出完整性与一次性任务

2026-12-16 在 GKE 的两个临时 gVisor Pod 中复现了 [sandboxd Start 静默丢失输出](https://github.com/kubernetes-sigs/agent-sandbox/issues/2347)。另一组实验复现了[删除已完成的 Pod 后任务再次执行](https://github.com/kubernetes-sigs/agent-sandbox/issues/2522)。sandboxd 和控制器均为 v1.0.12，未升级共享控制器或演示环境。

| 调用方式与读取行为 | 长度和 SHA-256 均正确 | 退出码为 0 | 每次收到的字节数 |
| --- | ---: | ---: | ---: |
| Start，暂停 1 秒 | 6/6 | 6/6 | 2,097,152 |
| Start，暂停 7 秒 | 0/6 | 6/6 | 2,035,712 |
| 演示使用的 Execute，单次响应对照 | 6/6 | 6/6 | 2,097,152 |

[流式客户端](agent_sandbox/stream.py)通过本机 TCP 连接，关闭 gRPC 带宽探测，每读一个标准输出事件等待 5 毫秒。子进程写完 2 MiB 零字节后创建完成标记并退出。客户端看到标记后暂停一次。每个 Pod 跑三对，交替调整长短暂停的先后顺序。长暂停每次都丢失 60 KiB，与 [5 秒排空超时](https://github.com/kubernetes-sigs/agent-sandbox/blob/v1.0.12/packages/sandboxd/pkg/server/process.go#L832-L847)在 gRPC 仍在发送时关闭管道的行为一致。[演示适配器](../apps/demo/ail_demo/k8s_sandbox.py)使用一次性返回结果的 Execute。[对照组](agent_sandbox/execute.py)请求同样的数据量，没有流式暂停。结果仅覆盖这套环境中的合成输出。[输出记录](agent_sandbox/records/output.jsonl)

| Claim 报告 Finished=True/PodSucceeded 后的操作 | 再次成功执行的 Claim | 成功执行总次数 |
| --- | ---: | ---: |
| 保持原状 | 0/3 | 3 |
| 只删除 Pod | 3/3 | 6 |
| 删除 Sandbox | 0/3 | 3 |

[一次性任务](agent_sandbox/oneshot.py)保留 Claim，预热池为零副本，设置 restartPolicy 为 Never、完成后 TTL 为 1,800 秒、shutdownPolicy 为 Retain。每次都核对资源归属链，并检查成功 Pod 日志中的唯一执行标记是否匹配该 Pod 的 UID。删除 Pod 后，同一个 Sandbox 创建了新 Pod。Claim 的 Finished 条件曾消失，随后以新的完成时间恢复。Never 约束同一 Pod 内的容器重启，[控制器仍能创建缺失的 Pod](https://github.com/kubernetes-sigs/agent-sandbox/blob/v1.0.12/controllers/sandbox_controller.go#L1947-L1964)。有副作用的任务应按稳定的业务操作 ID 去重。

删除 Sandbox 后，在每轮约一分钟的观察期内都未发现重建。上游报告将这条路径关联到 v1.0.13 的[后续改动](https://github.com/kubernetes-sigs/agent-sandbox/pull/2390)。本次没有测试更新版本、等待 TTL 到期或模拟节点排空。照片演示运行常驻 sandboxd，使用 OnFailure。本次没有调用模型，实验不能证明照片编辑会重复执行。[Claim 记录](agent_sandbox/records/oneshot.jsonl)

在仓库根目录运行。实测命令依赖当前实验集群上下文、ail-agent-sandbox 命名空间里的 ail gVisor 模板和管理临时测试资源的权限，可能触发节点扩容。输出实验命令执行两次可得到两个独立 Pod 的数据。

```sh
python3 -m unittest discover -s experiments/agent_sandbox
python3 -m experiments.agent_sandbox.output --live --context "$LAB_CONTEXT"
python3 -m experiments.agent_sandbox.oneshot --live --context "$LAB_CONTEXT" --rounds 3
```

## 响应丢失后的沙箱创建与命令重试

2026-12-16，创建请求断线后直接重发，**4 次试验每次都分配了两个可用沙箱**。追加文件的命令在输出流中断后自动重发，4 次也都写了两次，调用方却都收到了退出码 0。实验运行在 GKE Linux/AMD64 上，使用 OpenSandbox Server 和 Python SDK 1.3.1、BatchSandbox 和 gVisor。只对比客户端策略，未改变线上应用行为。

**[创建沙箱](retry/create.py)。** 观察端先通过元数据查询确认新沙箱已出现。客户端确认尚无可读响应后断开 HTTP 连接。每对试验中，重发组再次发送相同的请求体和 `X-Request-ID`。查找组使用本次运行内独立生成的随机操作标签重新查询，不使用观察端记录的沙箱 ID。仅在匹配到唯一实例后等待它运行，并用 `/ping` 确认 execd 可用。到期仍无匹配或出现多个匹配时停止恢复，不自动重发。

| 每组 4 次试验 | 直接重发 | 按标签查找 |
| --- | ---: | ---: |
| 创建请求数 | 8 | 4 |
| 能响应 /ping 的不同沙箱数 | 8 | 4 |
| 选回原沙箱 | 0/4 | 4/4 |
| 从断线到选中的沙箱响应 /ping 的耗时中位数 | 4.240 秒 | 3.178 秒 |

两组都在一次正常创建成功后开始。恢复计时不含额外实例的可用性检查和清理。标签能帮助单个调用方找回原沙箱，无法阻止多个客户端同时创建。要由服务端保证幂等，还需要处理并发提交、同一标识对应不同请求体等情况。

**[执行命令](retry/commands.py)。** 各组共用一个对照沙箱。每条命令向独立的空文件追加一个字节，打印唯一标记后短暂休眠。客户端分别模拟首次请求进入 HTTP 传输层前失败，以及读到标记后、收到退出事件前断流。使用 SDK 文件接口独立读回字节数。[演示应用的封装](../apps/demo/ail_demo/sandboxes.py)会在异常后重试。保守组只在故障注入能证明请求没有发出时才重试。

| 每种场景、每组 4 条逻辑命令 | 应用组写入次数 | 保守组写入次数 | 保守组结果 |
| --- | ---: | ---: | --- |
| 无故障 | 4 | 4 | 4 次退出码为 0 |
| 首次请求在发送前失败 | 4 | 4 | 4 次退出码为 0 |
| 收到标准输出后断流 | 8 | 4 | 4 次退出码未知 |

断流后，应用组的第二次执行成功，4 次都返回退出码 0。保守组能观察到写入，但无法确认命令最终是否成功，不能把提前返回算作执行加速。故障注入使用了 SDK 和 HTTPX 的内部接口。普通超时本身无法证明请求没有发出去。

[逐次记录](retry/records/gke.jsonl) · [执行脚本](retry/run.py) · [离线统计](retry/summarize.py)

每种场景逐轮交换先后顺序。创建对照开始前已回收命令实验的沙箱。所有实验沙箱都设置了 900 秒生存期，并在实验中显式删除。在仓库根目录使用 demo 测试依赖离线复算。最后一条命令会在指定验证集群创建临时资源，可能触发节点扩容。需已有演示镜像、OpenSandbox 服务和对应 Secret，以及创建临时客户端和检查清理结果的权限。实验不调用模型。

```sh
python3 -m experiments.retry.summarize
PYTHONPATH=apps/demo python3 -m unittest discover -s experiments/retry
python3 -m experiments.retry.run --live --context "$LAB_CONTEXT" --rounds 4
```

## Pi 照片任务：等图片写入后再调用 finish

2026-12-16，在 Pi 适配器中等待慢速图片编辑完成后，每个任务上报的文本 Token 中位数下降了 **62.2%**。成图时间没有稳定缩短。实验只在临时客户端中运行，线上演示保持原有行为。

两组每次都在 AMD64 GKE 验证集群里新建 OpenSandbox + gVisor 沙箱，使用同一张合成合照、月球主题、Pi 0.83.0、HiRoute 和真实文本模型。临时 MCP 服务通过 Agentgateway 提供照片工具，通过 OpenSandbox SDK 操作沙箱。[实验客户端](finish/client.py)使用固定变换并带有明确标记的占位图片后端，按此前一次 Magpie 编辑实测值加入 38,318 毫秒延迟。共 4 对，逐轮交换先后顺序。8 个任务均由 Agent 一次完成，图片编辑各执行一次，最终图片解码后的 RGB 摘要相同。

| 每个任务的中位数 | 轮询组 | 等待组 | 配对差值中位数（等待 − 轮询） |
| --- | ---: | ---: | ---: |
| `finish` 调用次数 | 5 | 1 | −4 |
| 文本模型调用次数 | 8 | 4 | −4 |
| 总 Token，含缓存输入 | 9,915 | 3,751.5 | −6,167 |
| 未缓存输入 Token | 2,068 | 953 | −1,110 |
| 输出 Token | 581 | 239.5 | −343 |
| 开始任务至可见成图（毫秒） | 46,583.5 | 46,804 | +219.5 |

**轮询组**的 [finish.py](../apps/demo/sandbox/finish.py) 每次最多等 7 秒，图片未就绪就让 Agent 再试。**等待组**在 Agent 请求 `finish` 时先校验任务和沙箱身份，再等待本任务已有的图片编辑协程写完文件，最后通过 MCP 发出调用，避免长时间占用网关请求。图片工具仍立即返回，由 Agent 决定调用 `finish`，沙箱负责生成带标记的成图。应用检测最终文件的机制和存储方式均未改动。

慢速组每一对的等待方案都减少了模型调用，4 对中有 2 对更早出图。图片编辑与原有轮询在时间上重叠，因此主要收益是节省 Token。另做 2 对不加延迟的对照，两组都是 1 次 `finish`、4 次文本模型调用。Token 总数包含缓存命中，不能直接换算成费用降幅。表格最后一列先逐对相减再取中位数。样本量不足以评估长尾延迟或真实图片服务的成功率。

[慢速记录](finish/records/slow.jsonl) · [快速记录](finish/records/fast.jsonl) · [统计代码](finish/summarize.py)

在仓库根目录离线复算。测试使用 demo 的测试依赖。

```sh
python3 -m experiments.finish.summarize experiments/finish/records/slow.jsonl
python3 -m experiments.finish.summarize experiments/finish/records/fast.jsonl
PYTHONPATH=apps/demo python3 -m unittest discover -s experiments/finish
```

在已部署的验证集群中复测时，将 `LAB_CONTEXT` 设为预期的当前 kubectl 上下文。[执行脚本](finish/run.py)复用已部署的 Pi 演示镜像、沙箱客户端配置、`demo-app` 和 `ail-hiroute-direct` Secret 及内部推理网关。临时资源使用本轮独立密钥，退出时清理。实测会消耗模型额度，也可能触发节点扩容。快速对照使用 `--rounds 2 --delay-ms 0`。

```sh
python3 -m experiments.finish.run --live --context "$LAB_CONTEXT" --rounds 4 --delay-ms 38318
```

## 本地验证和上游跟踪

2026-12-14 至 15 日的实验使用合成输入。已运行的组件和切换步骤见 [Kind 部署说明](../docs/local.zh.md)。[离线验证](records/virtual-test-2026-12-15.txt)覆盖四套配置，225 项通过，14 项跳过。该检查覆盖清单和已发布的元数据，下文运行数据来自单独实测。

| 排查内容 | 验证依据 | 上游 Issue 和 PR |
| --- | --- | --- |
| HiRoute Chat Completions 与 Responses 兼容性 | [复测前](harness/records/paired.jsonl)、[复测后](harness/records/paired-post550.jsonl)及[流式事件](harness/records/stream-events.json) | store=false 处理 [#547](https://github.com/higress-group/HiRoute/issues/547) / [#549](https://github.com/higress-group/HiRoute/pull/549)，断流 [#548](https://github.com/higress-group/HiRoute/issues/548) / [#550](https://github.com/higress-group/HiRoute/pull/550) |
| OpenSandbox 首次端点更新 | [控制器冲突及独立的重放测试](sandbox/records/opensandbox-replay-and-conflicts.json) | [#3746](https://github.com/opensandbox-group/OpenSandbox/issues/3746) / [#3747](https://github.com/opensandbox-group/OpenSandbox/pull/3747) |
| 空闲 sandboxd 退出 | [12 次实测](sandbox/records/sandboxd-shutdown.jsonl)及[中位数](sandbox/records/sandboxd-shutdown.json)。held 组在就绪约 3 秒后再请求删除。 | [#2675](https://github.com/kubernetes-sigs/agent-sandbox/issues/2675) / [#2676](https://github.com/kubernetes-sigs/agent-sandbox/pull/2676) |
| macOS 只读目录复制 | PR 中的 REST 对照覆盖 0500、0550、0555 和 0755 权限，每种都测有无符号链接两种情况。 | [#2678](https://github.com/kubernetes-sigs/agent-sandbox/issues/2678) / [#2679](https://github.com/kubernetes-sigs/agent-sandbox/pull/2679) |
| macOS PTY 启动 | [计时探针](sandbox/records/sandboxd-pty.json)记录的 800 次基线调用中有 6 次输出为空，退出码均为零。 | [#2680](https://github.com/kubernetes-sigs/agent-sandbox/issues/2680) / [#2681](https://github.com/kubernetes-sigs/agent-sandbox/pull/2681) |
| gVisor overlay 删除文件 | [实测数据](runtime/unlink/results.json)及 [benchstat](runtime/unlink/benchstat.txt) | [#18674](https://github.com/gvisor/gvisor/issues/18674) / [#18675](https://github.com/gvisor/gvisor/pull/18675) |

上表记录提交的方案，合并状态以各 PR 为准。OpenSandbox 1.3.1 另附[延迟](sandbox/records/opensandbox-1.3.1-latency.jsonl)、[数据路径](sandbox/records/opensandbox-1.3.1-paths.jsonl)、[生命周期](sandbox/records/opensandbox-1.3.1-lifecycle.jsonl)、[突发并发](sandbox/records/opensandbox-1.3.1-burst.jsonl)和[演示](sandbox/records/opensandbox-1.3.1-demos.jsonl)的逐次记录。

## Kind 上的 OpenSandbox 1.3.1

2026-12-14，ARM64 Kind v1.34.3 实验集群从 1.2.1 升级到 [1.3.1](https://github.com/opensandbox-group/OpenSandbox/releases/tag/release-1.3.1)。升级前创建的沙箱在 Server 和 Controller 更新后可重新连接，文件内容一致，命令执行成功。新建的 gVisor Pod 使用 execd 1.3.1。两个控制台和 MCP 服务内的 Python SDK、MCP 均为 1.3.1。演示继续使用 Server Proxy 和默认的 200 毫秒等待。[实验数据汇总](sandbox/records/opensandbox-1.3.1.json)保留了各组结果。

**命令延迟。** 每个配置用两个新沙箱，共 6 个。SDK 和 HTTP 各走代理和直连两条路径，轮换执行同一条 Python 探针命令。SDK 经 Server Proxy 时，每组 16 个样本，默认配置、20 毫秒、0 毫秒的总耗时中位数分别为 218.50、35.52、14.39 毫秒。默认配置从收到完成事件到返回的中位数为 201.83 毫秒。仅在临时沙箱覆盖 `EXECD_API_GRACE_SHUTDOWN`。6 个沙箱均通过标准输出、标准错误、退出码 17 和后续命令检查，仍需按客户端验证缩短等待的适用范围。

**数据路径。** 三条路径共用同一个预热沙箱。每种文件大小在每条路径上往返 6 次，用 SHA-256 校验。表内传输耗时为中位数，单位为毫秒。临时 Ingress Gateway 仅允许测试客户端在集群内访问，使用 URI 路由。服务发现需要跨命名空间列举和监听 BatchSandbox。演示的访问路径保持不变。

| 路径 | 上传 / 下载 8 MiB | 上传 / 下载 32 MiB | 100 条并发 printf 命令的 p95 |
| --- | ---: | ---: | ---: |
| Server Proxy | 22.25 / 19.16 | 98.79 / 62.59 | 552.92 |
| Ingress Gateway | 19.95 / 7.05 | 126.36 / 29.59 | 436.58 |
| 直连 execd | 18.88 / 6.27 | 109.05 / 26.42 | 406.91 |

每条路径各运行一批 10、50 和 100 并发命令，480 条输出均正确。另测两批并发创建 3 个沙箱（每个 1 CPU、512 MiB），一批并发创建 10 个沙箱（每个 250m、256 MiB），均完成创建、首条命令和回收。未测试 100 个沙箱同时创建或节点故障。测试期间观察到 17 次控制器更新冲突。清理后没有遗留测试 Pod 或 BatchSandbox。35 秒 TTL 返回 HTTP 400，60 秒 TTL 的单个沙箱在 61.19 秒后消失。出站测试分别为放行 200、拒绝 403、直连超时。

**异常处理。** 在命令写入后主动中断响应，再显式重复追加同一字节，数据从一字节变为两字节。离线模拟中，SDK 会拒绝没有终止事件的前台命令，但应用封装尝试了 8 次。收到没有数值退出码的错误时，应用仍将其转为 0。读取和销毁异常也可能被应用隐藏。合成照片使用占位后端，一次完成。只读发布诊断遇到一次模型断流，重试后停在人工确认前，未执行修复。

## OpenSandbox 与 Kubernetes Agent Sandbox

**2026-12-14，本机实测。** 这轮对照使用 OpenSandbox 1.2.1 作为两个演示的默认管理器。对于一次分配后连续执行短命令、传文件的任务，优先试用 Kubernetes Agent Sandbox v1.0.12。对频繁创建和销毁的单次任务，先看是否需要等旧 Pod 完全退出才能再分配资源。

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
- **隔离与失败处理。** 两侧的允许目标均返回 200，拒绝目标返回 403，绕过代理直接访问客户端可达的集群内测试服务均超时。命令返回 17 后仍可执行下一条命令。首次尝试 35 秒 TTL 时 OpenSandbox 返回 422，要求至少 60 秒。改用 60 秒，两边的 Pod 分别在 60.52 秒和 61.55 秒消失。网络、失败和 TTL 各为单次功能验证。
- **空闲开销。** 同时保持两侧各一个空闲沙箱，读取 kubelet 6 次，按时间戳去重。工作集内存中位数分别为 23.72 和 25.52 MiB。约 50 秒的 CPU 累计差值折算为 0.35 和 5.62 毫核。后者每秒执行一次 HTTP 就绪探针。OpenSandbox 控制器和 server 的工作集分别为 29.32 和 121.61 MiB，另一侧控制器为 21.67 MiB。没有计入共享 Kubernetes、客户端、MCP 或路由服务，短时读数不宜外推容量。

### 控制条件和范围

Apple M4 Pro、Colima 6 核 / 12 GiB、Kind v1.34.3。同一 ARM64 Worker、gVisor、UID 10001、1 CPU / 512 MiB，主容器镜像 ID 全部一致。每侧先做一次不计分的冒烟测试，然后交替运行。24 张 2048 × 1536 合成测试图都得到相同 SHA-256 的 1536 × 1152 JPEG。两侧均使用只允许代理出站的 NetworkPolicy。通过独立命名空间、init 容器注入 sandboxd 和受限的临时客户端进行比较。没有调用模型或付费图片服务，未切换演示的 MCP 服务。并发只测到 2，不代表吞吐上限。

### 复核与复跑

从仓库根目录执行。第一条只读已有记录，后两条会在指定的本地集群创建临时实验资源。

```sh
python3 experiments/sandbox/summarize.py
experiments/sandbox/run.sh --smoke
experiments/sandbox/run.sh
```

原始记录在 `experiments/sandbox/records/{samples,idle}.jsonl`。复跑输出到 `.out/sandbox-run.*`。需要已部署的 [Kind 环境](../docs/local.zh.md)、空的 `ail-compare` 命名空间、官方 [v1.0.12 扩展控制器](https://github.com/kubernetes-sigs/agent-sandbox/releases/tag/v1.0.12)、同版 sandboxd 镜像，以及 Python 3.11+、pip 和 protoc 36.2。客户端的 gRPC 依赖仅放入临时 Pod。脚本退出时清理测试资源，保留控制器、CRD 和命名空间。实测批次分步执行，封装脚本另行通过冒烟测试。

其他实验见[未来计划](../docs/roadmap.zh.md)。早期设计可用 `git show 30c5890:experiments/README.zh.md` 查阅。

## 两个演示的端到端对照

2026-12-14，在同一个 Kind 集群切换两次后端，按 OpenSandbox 一轮、Agent Sandbox 三轮、OpenSandbox 两轮的顺序测试。每轮提交合成测试图和一次发布诊断，使用同一模型组 `group/free-models`。照片任务使用提前准备的沙箱和占位图像服务。诊断按需创建沙箱，结束于等待人工确认。没有应用修复。

| 客户端观察到的中位数 | OpenSandbox | Kubernetes Agent Sandbox |
| --- | ---: | ---: |
| 照片任务至可见结果 | 4.935 秒 | 4.592 秒 |
| 照片任务总 token | 6,897 | 5,218 |
| 发布诊断至待确认 | 8.142 秒 | 7.838 秒 |
| 其中沙箱校验 | 2.741 秒 | 2.148 秒 |
| 发布诊断总 token | 3,466 | 3,445 |

两个后端均一次完成 3/3 个照片任务。每次依次调用规范化、图像工具、收尾，输出 1008 × 672 的 JPEG。两侧也都在 3/3 次诊断中读取部署、Pod 和事件，验证了就绪探针应从 8081 调整到 8080。测量按约 300 毫秒间隔轮询；图片出现后继续等待 Agent 最后一轮完成再统计 token。两边的工具描述、参数和响应不同，模型组的实际选路也可能变化。每项仅 3 次，无法据此判断哪种管理器普遍更快或更省钱。

逐轮记录见 `experiments/sandbox/records/demos.jsonl`。[在 Kind 切换后端](../docs/local.zh.md)后，用 `python3 experiments/sandbox/demo.py agent-sandbox` 或 `python3 experiments/sandbox/demo.py opensandbox` 验证。使用 `--repeat` 会覆盖上一次的测试卡和待确认诊断。此脚本会通过配置的模型服务发送测试提示词和演示工作负载证据，可能产生费用。

## MCP 经 Agentgateway 与直连的对照

2026-12-14，Kind 本地实测。**保留网关作为默认入口。** 直连的工具发现较快，但在准备好的会话中，同一轮的工具调用耗时差中位数仅为 0.29 和 0.06 毫秒。无法由此解释秒级任务耗时差异。

A 组经过 Agentgateway 内部监听器和角色策略。E 组由客户端直连同一组 MCP 服务。两组均在服务端验证 Bearer 凭证。模型通过 HiRoute 使用 `hiroute-kubernetes-fixed-native`。沙箱使用 OpenSandbox 和 gVisor，出站仍由 Agentgateway 管理。

### 协议开销

每条路径各 30 轮，交替先后顺序。每轮创建新的 HTTP 客户端，发现耗时从 initialize 到完成 initialized 通知和 tools/list。调用计时复用同一会话。表内为毫秒，中位数 / P95（最近秩）。最后一列先计算每对样本的 A 减 E，再取中位数。

| 操作 | A 经网关 | E 直连 | 配对差中位数 |
| --- | ---: | ---: | ---: |
| 照片工具发现 | 5.46 / 7.07 | 4.78 / 7.77 | 0.68 |
| 已有沙箱执行 true | 210.75 / 213.52 | 210.01 / 214.06 | 0.29 |
| 排障工具发现 | 6.27 / 7.52 | 5.29 / 6.27 | 1.01 |
| 读取 checkout Deployment | 7.65 / 10.51 | 7.46 / 8.82 | 0.06 |

120 次调用都通过了返回值校验，两组对应工具定义的 SHA-256 一致。未认证请求均返回 401。照片操作员只能发现沙箱命令工具，越权编辑被拒绝。网关返回 HTTP 400 和 JSON-RPC 错误，直连返回 HTTP 200 且 MCP 的 isError 为真。操作员在排障端看不到任何工具。两组均未给 Agent 写入权限。

### 工作流结果和限制

每侧各运行 3 次合成照片任务和 3 次只读诊断，均关闭预热。复用应用的 Worker、Console、DeepSeek Harness、模型中继和真实沙箱。下表从任务开始计到工作流退出，包含清理，不含浏览器。图片后端为占位实现。

| 指标 | A 经网关 | E 直连 |
| --- | ---: | ---: |
| 照片成功 / 耗时中位数 | 3/3 · 8.617 秒 | 3/3 · 7.481 秒 |
| 照片 token 中位数 | 4,942 | 4,968 |
| 诊断至待确认 / 耗时中位数 | 3/3 · 12.238 秒 | 3/3 · 10.112 秒 |
| 全部模型调用均记录为成功的工作流 | 4/6 | 4/6 |
| 模型调用记录成功数 | 21/24 | 21/23 |

六次诊断均确认探针应由 8081 改为 8080，没有执行修复。两组各有 2 次诊断存在未成功的模型调用记录，缺少完整用量，故不比较诊断总 token。原始记录的 ok 要求业务目标达成且所有模型调用都成功。现有记录不能确定具体失败原因，也不能把端到端差异归因于 MCP 路径。

两组共用实验专用的窄接口。照片 MCP 与客户端在同一 Pod，接收两个工具，命令仅限当前实验沙箱里的 true、normalize 和 finish。排障 MCP 在同一节点的另一 Pod，复用 release-reader 的只读实现。Agentgateway 在另一个节点，测量包含网络跳转。正式环境照片工具的多服务聚合、外部入口和出站代理不在对照范围。Prometheus 在混合窗口采到的网关工作集峰值为 29.5 MiB，网关一直运行，不能视为直连可节省的内存。

### 复跑

原始记录在 `experiments/mcp/records/`。后两条命令只面向本机 Kind 实验环境，要求演示镜像已导入、OpenSandbox 和 Agentgateway 正常、checkout 保持演示故障。脚本使用随机命名的临时服务、路由、凭证和网络策略，退出时按本次运行标签清理。只有显式指定 `--demos` 才会发送测试提示词和演示工作负载证据给配置的模型，可能产生费用。

```sh
python3 experiments/mcp/summarize.py
python3 experiments/mcp/run.py --rpc 30 > .out/mcp-rpc.jsonl
python3 experiments/mcp/run.py --rpc 30 --demos 3 > .out/mcp-live.jsonl
```

## Higress 数据面对照

2026-12-14，在同一 Kind 环境重新测试 A（Agentgateway）、D（Higress）和 E（直连）。三组沿用相同工具、HiRoute 模型、OpenSandbox 和 gVisor，每轮轮换起始组。A 和 D 位于同一个 Worker。原有演示继续走 A，D 只处理实验请求。

D 使用官方 Higress Gateway 2.2.8 ARM64 镜像中的数据面进程，静态配置两个内部监听器、两个工作线程和 V8 Wasm。加载 Key Auth 2.0.1 和 MCP Server 2.0.3，后者使用 `mcp-proxy`、HTTP 和 legacy 协议策略。没有安装 Higress Controller、Pilot 或 Console。用初始化响应里的服务名及临时收窄的工具列表确认 MCP 插件实际生效。三个路径均返回相同的常规工具定义哈希，缺少凭证时均返回 401。操作员无法调用照片编辑工具或读取发布工具。Higress 透传调用者身份，服务端仍执行角色限制，未验证单靠 Higress 的逐角色工具授权。

### 三组实测

每格 30 次，单位为毫秒，数值为中位数 / 最近秩 P95。全部 180 次返回值均通过校验。

| 操作 | A Agentgateway | D Higress 原生 MCP | E 直连 |
| --- | ---: | ---: | ---: |
| 照片工具发现 | 6.25 / 8.69 | 6.71 / 10.11 | 5.05 / 6.02 |
| 沙箱执行 true | 211.18 / 213.56 | 213.15 / 217.22 | 210.50 / 212.36 |
| 排障工具发现 | 6.77 / 9.02 | 8.49 / 11.03 | 5.57 / 8.24 |
| 读取 Deployment | 8.29 / 11.29 | 10.87 / 12.88 | 8.20 / 11.92 |

D 相对 A 的配对调用延迟中位数分别增加 2.09 和 2.60 毫秒。另做一轮不调用模型的三组实验，仅在 D 中关闭 MCP 插件、保留 Key Auth 和 HTTP 转发。180 次调用均成功。此时 D 相对 A 的两个配对差分别为 +0.01 和 −0.38 毫秒。透明转发没有执行 MCP 工具列表过滤，不能等同于原生代理。

| 业务任务，每侧 3 次 | A | D | E |
| --- | ---: | ---: | ---: |
| 照片任务耗时中位数 | 9.482 秒 | 8.283 秒 | 8.744 秒 |
| 照片任务 token 中位数 | 4,935 | 4,941 | 4,931 |
| 发布诊断耗时中位数 | 10.441 秒 | 9.471 秒 | 8.301 秒 |
| 达成业务目标 | 6/6 | 6/6 | 6/6 |
| 所有模型调用均记录成功的任务 | 4/6 | 4/6 | 5/6 |
| 模型调用成功记录 | 21/23 | 21/25 | 21/22 |

所有照片均由 Agent 完成，图片服务为占位实现。九次诊断均提出 8081 改为 8080，停在待确认。五次诊断的模型调用记录不完整，不统计其总 token。样本量小，模型调用次数有波动，无法将秒级差异归因于网关。

同一运行窗口内，按 kubelet 时间戳去重后，A 和 D 数据面 Pod 的工作集内存中位数分别为 30.0 MiB（13 个读数）和 531.6 MiB（14 个读数）。D 为每个监听器分别加载两个插件。另一次透明转发的短测试只采到一个运行期读数约 72 MiB。以上均不含控制面，不宜据此推算其他配置下的内存上限。

### 复跑 Higress 组

沿用上节环境，需要 crane 及能访问官方镜像仓库的 Worker。实验脚本校验插件 SHA-256。实测预先把镜像导入 `hiroute-k8s-worker` 的 containerd，ARM64 镜像清单摘要为 `sha256:609fa7aaa6f40cf542d3869b14f0b7f654830959f1962491c9df56a15fdca1ff`。最后一条命令调用配置的模型，可能计费。

```sh
python3 experiments/mcp/summarize.py experiments/mcp/records/higress.jsonl
python3 experiments/mcp/run.py --higress pass --rpc 30 > .out/mcp-higress-pass.jsonl
python3 experiments/mcp/run.py --higress native --rpc 30 --demos 3 > .out/mcp-higress.jsonl
```

原始数据位于 `experiments/mcp/records/higress*`。参考 [Higress 静态 Wasm 配置](https://github.com/higress-group/higress/blob/v2.2.8/docs/developers/wasm-runtime-verification/basic-auth-envoy.yaml)及 [MCP 代理配置](https://github.com/higress-group/higress/blob/v2.2.8/plugins/wasm-go/extensions/mcp-server/README.md)。

## runc 与 gVisor 的运行时开销

**2026-12-14，Kind 实测。** 两个正式演示的 MCP 请求继续走 Agentgateway。由应用分别对 `/mcp` 和 `/release/mcp` 执行工具发现，网关记录均为 200。HiRoute 继续负责模型路由。以下实验使用独立客户端直接调用沙箱管理器，不计入 MCP、模型或图片服务的耗时。

建议保留 gVisor 作为 Agent 任务默认运行时。按两个管理器分别计算，首条命令的中位数只增加约 24 和 5 毫秒。连续创建、读取和删除小文件的耗时约为 runc 的 2.87 和 2.45 倍，需优先关注文件密集型任务。计算负载的差异小得多。runc 只执行固定的合成负载，以下网络测试不能证明两种运行时提供相同的隔离。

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

### 方法和边界

- 同一台 M4 Pro、Colima 6 核 / 12 GiB、Kind v1.34.3、ARM64 Worker、同一镜像 ID 和 UID 10001。每个沙箱 1 CPU、512 MiB，不挂载服务账号令牌或宿主机目录。核对 Pod 的运行时设置及实际内核，runc 1.2.9 返回 `6.8.0-117-generic`，runsc release-20261123.1 返回 `4.19.0-gvisor`。
- 每个管理器交替测试两种运行时，各 12 次冷启动、6 次预热、3 批双并发、1 次网络与异常检查、1 次到期回收，合计 104 个不同 Pod。已缓存镜像。每次冷启动后执行 5 次短命令，验证 1 和 8 MiB 传输，处理同一张合成图。48 个结果的 SHA-256 一致。计算和小文件循环在沙箱内计时，计算读取一次 8 MiB 后在内存中做 32 次哈希。其余延迟由客户端计时，表内为中位数。删除完成按 100 毫秒间隔检查，双并发和回收结果只作为本次观察。
- OpenSandbox 1.2.1 两个临时服务端在第二台工作节点，共用原管理器的控制器。Kubernetes Agent Sandbox v1.0.12 使用单独的模板和预热池。OpenSandbox 预先持有实例，另一侧按 Claim 分配，12 次全部确认命中。建议在同一管理器内比较。跨管理器差异还包括服务代理、SDK、就绪探针和 gRPC 通信。
- 空闲工作集取 kubelet 6 次采样的去重中位数，CPU 取 38 至 60 秒有效观察窗口内的累计差值。每组只有一个空闲 Pod，未包含管理服务和完整虚拟机开销。四组代理放行均为 200、拒绝均为 403、直连测试服务均超时。命令以 17 退出后仍可运行下一条命令。60 秒 TTL 的 Pod 在 60.7 至 61.9 秒消失。未测试恶意代码、节点故障或高并发上限。

### 复核和复跑

记录位于 `experiments/runtime/records/`。复跑需要前面两套管理器的 Kind 实验环境、空的 `ail-compare` 命名空间和已缓存的 ARM64 实验镜像（含 `ail-demo:agent-sandbox` 客户端）。后两条命令创建临时资源并在结束时清理。脚本输出位于 `.out/runtime-test.*`。完整数据分批采集，封装入口另做了四组冒烟验证。

```sh
python3 -B experiments/runtime/summarize.py
experiments/runtime/run.sh --smoke
experiments/runtime/run.sh
```

## gVisor 下的进程组

2026-12-15 实测，Kubernetes Agent Sandbox v1.0.14 原版在两版 gVisor 上都[跳过了 7 项测试](https://github.com/kubernetes-sigs/agent-sandbox/blob/v1.0.14/packages/sandboxd/pkg/server/process_test.go#L141-L150)。用 Go 测试覆盖文件仅移除 `skipIfGVisor(t)` 调用后，每种运行时各测 3 轮，7 项全部通过。本机未复现[上游报告的取消失败](https://github.com/kubernetes-sigs/agent-sandbox/pull/1379#discussion_r3846525965)。

| 运行时 | v1.0.14 原版 | v1.0.14 取消跳过 | v1.0.12 取消跳过 | 直接向进程组发信号 |
| --- | ---: | ---: | ---: | ---: |
| runc 1.2.9 | 7 项通过 | 21/21 | 6/6 | 150/150 |
| runsc 20261123.1（已安装） | 7 项跳过 | 21/21 | 6/6 | 150/150 |
| runsc 20261207.4（临时） | 7 项跳过 | 21/21 | 6/6 | 150/150 |

- 在 Kind 工作节点上直接启动独立的 OCI 容器，每套测试在三种运行时上共用同一份 Linux ARM64 测试程序，以 PID 1、UID 10001 运行，使用 Debian 12 的 dash 和独立 PID 命名空间。前两次试跑缺少外部命令 `true`，补齐后重跑。表内按顶层测试计数。本机部署的 v1.0.12 对应源码有 6 项，尚无关停测试。
- 另由 shell 启动测试程序，每种运行时上 v1.0.14 的 `Start` 和 `Execute` 取消后终止孙进程测试各通过 25 次。[独立程序](runtime/pgid_linux.go)绕过 sandboxd 的兜底清理，在组长存活、已退出待回收、已回收三种状态下，分别向进程组发送 SIGTERM 和 SIGKILL。每种组合用 `wait4` 核对孙进程的退出信号 25 次。
- [实验记录](runtime/records/gvisor-lifecycle.json)仅覆盖直接运行 OCI 容器的路径。本次未覆盖 Prow、其他架构及 Kubernetes 通过 containerd shim 启动的路径。节点运行时和 sandboxd 清理逻辑均保持原样。

[逐项结果](runtime/records/lifecycle-tests.jsonl)含子测试。编号 2 至 4 是移除跳过调用后的三轮 v1.0.14 测试。

## gVisor 小文件读写

2026-12-15 实测，runsc 从 20261123.1 升到 20261207.4 对这组负载没有明显改善。当前版使用 Python pathlib 时每批耗时 21.70 毫秒，直接使用文件描述符时为 9.67 毫秒。两种方式都写入、校验并删除 256 个独立的 4 KiB 文件。允许合并文件的任务还能进一步缩短耗时。

| 每批 1 MiB 耗时中位数（毫秒），3 CPU 配额 | runc 1.2.9 | runsc 20261123.1 | runsc 20261207.4 |
| --- | ---: | ---: | ---: |
| 256 个文件，pathlib，/work | 5.08 | 21.70 | 21.64 |
| 256 个文件，pathlib，tmpfs | 3.52 | 17.61 | 18.35 |
| 256 个文件，直接使用文件描述符，/work | 2.54 | 9.67 | 9.46 |
| 单文件，关闭缓冲，分 256 次写和读，/work | 0.44 | 1.92 | 1.93 |
| 单文件，整块写和读，/work | 0.41 | 0.68 | 0.64 |

两版 runsc 各另取 4 个文件[跟踪](runtime/records/small-files/calls.json)，pathlib 每个文件触发 13 次相关调用（2 次 openat、3 次 fstat、2 次 ioctl、1 次 write、2 次 read、2 次 close、1 次 unlinkat）。直接使用文件描述符同时改变了路径构造和缓冲方式，测试假定已知长度的本地数据块能一次读写完整。测试使用缓存，未调用 fsync。

另按操作类型分批计时。当前 runsc 和 runc 的绝对差距在删除 256 个文件时最大（2.54 和 0.71 毫秒）。当前 runsc 在 tmpfs 上删除耗时 1.07 毫秒。[Overlay 的 UnlinkAt](https://github.com/gvisor/gvisor/blob/release-20261123.1/pkg/sentry/fsimpl/overlay/filesystem.go#L1887-L1902) 删除上层文件后会检查下层。镜像预置目录与运行时新建的同级目录对照结果波动较大，无法将差距归因于某个函数。分项计时不能直接相加推算 pathlib 的耗时。

**持续负载。** 在 /work 连续执行 20 批 pathlib 操作，每轮先取平均，再取各轮中位数。配额从 1 CPU 提至 2 CPU，当前版 runsc 每批从 42.49 降至 20.94 毫秒，新版从 44.77 降至 21.74 毫秒，runc 从 4.81 降至 4.76 毫秒。两档配额下，两版 gVisor 各 6 轮均在宿主侧观测到 CPU 限流。上表 3 CPU 对照未观测到限流。原部署配额保持不变。

**方法和记录。** 在同一台 ARM64 Kind 工作节点直接运行 OCI 容器，Python 3.12.16 作为 PID 1，以 UID 10001 运行，内存 512 MiB，CPU 周期 100 毫秒。runc 根目录为 ext4，runsc 采用默认 root:self overlay，均另挂载 64 MiB tmpfs。该实验不经过沙箱管理器，与前面的 Pod 对照环境有差异。轮换 6 种运行时顺序，上表每个容器预热后测 3 次取中位数，每组再取 12 个容器的中位数。

离线运行 `python3 -B experiments/runtime/summarize_files.py` 可核对[分项计时](runtime/records/small-files/full.jsonl)、[连续读写](runtime/records/small-files/sustained.jsonl)与[父目录对照](runtime/records/small-files/parents.jsonl)。[测试程序](runtime/small_files.py)在一次性容器内接收首测路径（`work` 或 `ram`）和模式（`full`、`sustained`、`parents` 或 `trace`）。宿主侧补充运行时、执行顺序和 cgroup 观测数据。

### 删除文件后还需要复查上层吗？

2026-12-15 的[实验补丁](runtime/unlink/candidate.patch)在上层删除成功后跳过对该层的 StatAt，保留下层检查和用于隐藏同名文件的 whiteout 逻辑。独立计数显示，每个构建、每种目录各删除 1,024 次，每次都少查一次上层，镜像预置目录的 1,024 次下层检查全部保留。[Go 测试程序](runtime/unlink/main_linux.go)验证了下层文件复制到上层后再删除、同名重建、删除后仍可读取已打开的文件，以及将文件重命名到已删除的路径。尚未运行上游完整测试套件。

| 负载 | 配对数 | 配对耗时变化中位数 | 95% 自助法区间 | 补丁更快的对数 |
| --- | ---: | ---: | ---: | ---: |
| 空文件，镜像预置目录，目录描述符 | 36 | −0.01% | −11.53% 至 +9.90% | 18 |
| 空文件，运行时新建目录，目录描述符 | 36 | −0.96% | −5.59% 至 +3.33% | 21 |
| 4 KiB 文件，独立删除阶段，首测 | 18 | −11.84% | −17.24% 至 −2.65% | 14 |
| 4 KiB 文件，独立删除阶段，复测 | 36 | −6.07% | −11.63% 至 −3.62% | 26 |
| 4 KiB 文件，完整 pathlib 循环，复测 | 36 | −3.30% | −5.20% 至 −0.82% | 25 |
| 4 KiB 文件，tmpfs 删除，复测 | 36 | −0.14% | −10.94% 至 +7.57% | 18 |

可重复的收益集中在 overlay 上的 4 KiB 文件删除。首次完整循环的区间包含零。另对官方 runsc 采集 CPU 样本，镜像预置目录中，overlay UnlinkAt 下的整段层级查询占 Sentry CPU 样本的 1.18%（当前版）和 0.88%（新版），其中包含必要的下层检查。采样覆盖创建和关闭，Go 计时仅覆盖删除。这处查询无法解释运行时之间的全部差距。

两份本地构建使用同一份[自动生成的 Go 源码](https://github.com/gvisor/gvisor/tree/37dfa981d3fd7384cab14095358ceb3fb134c8cf)，修改前的 filesystem.go 与 release-20261207.4 一致。源码快照附带的 systrap 预编译程序在 ARM64 启动失败，两份构建均使用上游生成器重新生成 ARM64 版本，仅实验组修改 overlay。节点运行时保持原样。

[配对数据与采样汇总](runtime/unlink/results.json)来自同一台 ARM64 工作节点，配额 3 CPU。Go 测试每个目录先预热 3 批，再测 32 批，每批 256 个空文件（参数 `blt 32`，轮换预置目录、新建目录和 tmpfs 的顺序）。Python 复测使用前文完整负载，反转首测的运行时顺序。各对分别计算耗时比减一，再取中位数，按对重采样 10,000 次。复测有 1 个容器、官方版本对照有 2 个容器缺少限流计数，所有计时均保留。

**上游跟进。** 使用生成的 Go 源码，Linux ARM64 上的 4 项 overlay 包测试通过，未运行完整 Bazel 套件。benchstat 独立比较[基线](runtime/unlink/before.txt)与[补丁](runtime/unlink/after.txt)两组中位数，复测的独立删除阶段耗时降低 8.48%（p=0.002），完整循环未达到显著水平（p=0.095）。空文件 tmpfs 对照慢了 8.25%（p=0.045）。上表采用逐对计算的不同口径。原始计时见[空文件配对](runtime/unlink/samples/paired.jsonl)、[Python 首测](runtime/unlink/samples/python.jsonl)、[复测](runtime/unlink/samples/replication.jsonl)、[runc 对照](runtime/unlink/samples/reference.jsonl)及[官方版本对照](runtime/unlink/samples/official.jsonl)。

## Pi 与 DeepSeek Harness

2026-12-14 在 ARM64 Kind（Kubernetes v1.34.3）实测。**关闭预热时，Pi 在 6 轮照片任务中都更早显示图片，配对差中位数为 2.026 秒。** 两侧都由 Agent 一次完成全部照片。发布诊断中，DeepSeek 6 次都到达人工确认，Pi 有 2 次失败。样本量有限，不据此更换默认 Harness。

### 成功与失败

| 任务 | Harness | 达成目标 | 达成目标且每次模型调用都成功 | 成功模型调用 / 总调用 |
| --- | --- | ---: | ---: | ---: |
| 照片 | DeepSeek | 6/6 | 4/6 | 24/26 |
| 照片 | Pi | 6/6 | 6/6 | 24/24 |
| 诊断 | DeepSeek | 6/6 | 3/6 | 18/21 |
| 诊断 | Pi | 4/6 | 4/6 | 13/17 |

照片用同一张合成测试卡、space 主题和占位图像后端。每次均依次调用沙箱命令、图像编辑、沙箱命令，并校验 1008 × 672 的 JPEG。诊断用相同中文问题，成功时读到 Deployment、Pod 和事件，在沙箱验证 8081 → 8080 的提议，停在人工确认前。没有执行修复。

Pi 的第 1 轮诊断读取 Deployment 后失败，第 6 轮在调用工具前失败。两次最后两条模型调用记录均未成功。DeepSeek 的 2 次照片和 3 次诊断虽有未成功的调用，仍达成目标。中继要求流式响应正常结束才记录成功。记录无法判定失败根因，也无法区分服务端和客户端的影响。

### 配对结果

各列均为中位数。差值先在同一轮算 Pi 减 DeepSeek，再取中位数。耗时单位为毫秒。启动和首次请求计入全部轮次。完成耗时只比较双方均达成目标的轮次，包含回收，照片可见时间单独计。标为“全成功”的行还要求双方所有模型调用成功。用量仅统计全成功且该字段完整的配对，缺失值不补零。

| 指标 | 对数 | DeepSeek | Pi | 配对差 |
| --- | ---: | ---: | ---: | ---: |
| 照片，运行时启动 | 6 | 613 | 139.5 | −478 |
| 照片，创建运行时至首次模型请求 | 6 | 1,148 | 168.5 | −979 |
| 照片，图片可见 | 6 | 8,706 | 6,686.5 | −2,026 |
| 照片，任务完成 | 6 | 9,890.5 | 7,671.5 | −2,304 |
| 照片，任务完成（全成功） | 4 | 9,100.5 | 7,617.5 | −1,174.5 |
| 照片，总 token | 4 | 4,916 | 3,763 | −1,185.5 |
| 照片，未缓存输入 token | 4 | 870 | 869 | −33 |
| 诊断，运行时启动 | 6 | 591 | 146.5 | −430.5 |
| 诊断，创建运行时至首次模型请求 | 6 | 1,040.5 | 167.5 | −846 |
| 诊断，任务完成 | 4 | 8,629 | 6,567.5 | −2,061.5 |
| 诊断，任务完成（全成功） | 2 | 7,050.5 | 6,939.5 | −111 |
| 诊断，总 token | 2 | 3,308 | 2,316.5 | −991.5 |

照片任务的缓存输入 token 配对差为 −1,152，解释了大部分总量差异。未缓存输入为每次调用的输入减缓存输入再求和，不能从总 token 直接推算费用。诊断仅有两对全成功样本，不能据此判断稳定的速度或成本优势。

### 条件与复跑

- 同一临时客户端镜像中用 DeepSeek Harness SDK 0.2.2rc2 与 Pi Agent Core 0.83.0。共 6 轮，每轮先照片后诊断，每项两侧串行，逐轮交换先后。每个任务新建运行时和沙箱，禁用提前准备。启动计时覆盖首次 `start()`，首次请求计时从创建运行时开始到本地中继收到请求。
- 复用上文 MCP 实验的临时 Agentgateway 路由和受限工具、实际 Worker 和 Console、OpenSandbox 1.3.1 与 gVisor。模型由 HiRoute 的 `hiroute-kubernetes-fixed-native` 提供。为 DeepSeek 补齐 Pi 诊断提示的三句限制，中继统一每次照片和诊断请求的输出上限为 256 和 768 token。框架的消息封装和错误恢复策略保留各自实现。模型服务缓存和实际响应可能波动。
- [逐轮记录](harness/records/paired.jsonl)只含实验配置、指标、工具名与结果标记。前两条命令离线运行。第三条需已有 Kind 实验环境、两个客户端镜像、HiRoute 授权和处于预期故障的 checkout。它会创建临时资源并发送测试提示及排障证据给模型，可能计费。结果另存到 `.out/`，不会替换控制台的任务。

```sh
python3 -B experiments/harness/summarize.py
python3 -B -m unittest experiments.harness.test_summary
python3 -B -m experiments.harness.run --live --rounds 6 > .out/harness-repeat.jsonl
```

### HiRoute #550 修复后复测

2026-12-15，两个 HiRoute 网关副本均已运行合入 [#550](https://github.com/higress-group/HiRoute/pull/550) 的本地版本 `83fe9737137a`。沿用上次的模型别名、测试卡、工具、输出上限、执行顺序和重试策略，仍然关闭预热。模型为真实调用，图片服务为占位实现，诊断止于人工确认。

**两侧均完成 6/6 个照片任务和 6/6 次诊断，84 次模型调用全部成功。** Pi 的诊断从 4/6 提升至 6/6。每个照片任务恰好调用模型 4 次，诊断 3 次，均未重复调用工具。DeepSeek 和 Pi 各调用模型 42 次，合计用量分别为 49,845 和 36,804 token。差异主要来自缓存输入，不能据此推算费用。

| 网关观测 | 修复前 | 修复后 |
| --- | ---: | ---: |
| 任务达成目标 | 22/24 | 24/24 |
| 成功的模型调用 | 79/88 | 84/84 |
| 开始输出后传输失败 | 9 | 0 |
| 迟到的 `commentary` 后正常结束 | 0/9 | 17/17 |

按实验时间窗和模型路由筛选，按请求发起顺序核对网关与客户端的成功标记和总 token（含缺失值）。[脱敏事件摘要](harness/records/stream-events.json)中的 `n` 从 1 开始，按[修复前](harness/records/paired.jsonl)和[修复后](harness/records/paired-post550.jsonl)各自记录中的调用顺序计数。17 个响应的消息在开始时没有阶段标记，结束时才标为 `commentary`，随后共完成 26 个函数调用并均收到 `response.completed`。两次实验的模型输出不同，结论限于本次观察到的流式场景。

下表沿用上文的配对口径，每项有 6 对完整样本，耗时单位为毫秒。

| 指标 | DeepSeek | Pi | 配对差 | Pi 较低的轮数 |
| --- | ---: | ---: | ---: | ---: |
| 照片，图片可见 | 7,567 | 6,684.5 | −905.5 | 6/6 |
| 照片，任务完成 | 8,741 | 7,648.5 | −1,081.5 | 5/6 |
| 照片，总 token | 4,976.5 | 3,757.5 | −1,237 | 6/6 |
| 诊断，任务完成 | 7,084.5 | 6,902.5 | −450.5 | 4/6 |
| 诊断，总 token | 3,329.5 | 2,370 | −962 | 6/6 |

离线复算新一轮结果：

```sh
python3 -B experiments/harness/summarize.py experiments/harness/records/paired-post550.jsonl
```

## OpenSandbox 与 Agent Substrate

2026-12-15，在独立的 ARM64 Kind 单节点集群上运行 OpenSandbox 1.3.1 和上游 [Agent Substrate v1.0.1](https://github.com/agent-substrate/substrate/tree/v1.0.1)。本次没有使用 kagent 的分支。**需要快速分配和恢复会话时，Substrate 的常驻 Worker 有优势。沙箱就绪后，OpenSandbox 每轮都更快完成图片往返，整套服务的空闲内存也更低。** 两个演示继续使用原有配置。

### 配对数据

在同一台 M4 Pro 的 Colima 虚拟机（6 核、12 GiB）中运行 Kubernetes v1.35.0。每批 12 对，逐轮交换先后。两侧主容器的 ARM64 镜像清单摘要相同，均使用 gVisor release-20261102.0、UID 10001、1 CPU 和 512 MiB。表中为毫秒中位数，按批次比较相邻两列。两批的 OpenSandbox 均按需新建 Pod。第一批的 Substrate 从模板的内存快照恢复，第二批关闭模板快照。两批都已缓存镜像，且同一台 Substrate Worker 已经就绪。

| 指标 | 第一批 OpenSandbox | Substrate 有快照 | 第二批 OpenSandbox | Substrate 无模板快照 |
| --- | ---: | ---: | ---: | ---: |
| 创建请求至首次有效应用响应 | 2,618.97 | 115.92 | 2,505.32 | 202.61 |
| 就绪后调用短 Python 任务 | 11.85 | 9.69 | 11.74 | 10.24 |
| 其中沙箱内子进程耗时 | 9.04 | 8.77 | 8.95 | 9.25 |
| 上传并写入 / 下载 1 MiB | 4.63 / 4.60 | 3.83 / 3.07 | 5.03 / 4.73 | 3.13 / 2.62 |
| 上传合成图、执行 normalize、取回 JPEG | 121.15 | 160.25 | 120.69 | 160.62 |
| 同步挂起 / 下次请求恢复 | HTTP 409 | 150.20 / 166.67 | HTTP 409 | 141.46 / 161.77 |

- **首次响应。** 每轮先启动同一客户端脚本，再从宿主发起创建计时，直到脚本确认应用返回预期 UID、内核和全新状态。OpenSandbox 经端口转发调用 REST，客户端通过 Server Proxy 访问应用端口，遇到 502 或 503 时每 50 毫秒再查一次。另一侧用 `kubectl-ate` 创建挂起的 Actor，由客户端通过 Agentgateway 路由器的 mTLS CONNECT 唤醒。Substrate 在 24 对中都先响应。首次响应不含安装、Worker 启动和模板准备，模板快照单次准备耗时约 11.45 秒。两侧的管理接口、传输和复用机制都有差异，不能据此推算两个空集群的冷启动速度。
- **就绪后。** 两侧使用同一固定 HTTP 服务。每个实例执行 5 次短 Python 子进程，共 240 次。未使用 OpenSandbox 的 execd 命令流接口。48 个实例均通过文件逐字节校验、退出码 17 后继续访问和 JPEG 校验，48 张 1536 × 1152 图片的 SHA-256 一致。没有调用模型、MCP 或付费图片服务。
- **状态保留。** 24 次 Substrate 同步挂起后重新建立连接，内存计数均从 2 变为 3，文件摘要均保持不变。关闭模板快照不影响运行中会话的挂起。OpenSandbox 的暂停接口 24 次均返回 409，错误说明当前 Kubernetes gVisor 配置不支持内置 rootfs 快照提交器。该结论限于本次后端组合。
- **空闲开销。** 清理任务后每隔 10 秒读取 kubelet，共 6 次，每次先把相关 Pod 的工作集相加再取中位数。OpenSandbox 的 Server 和 Controller 合计 187.57 MiB。Substrate 的 12 个 Pod 合计 853.20 MiB，包含控制和路由等 9 个 Pod、一个空闲 Worker、PostgreSQL 和 RustFS。两个存储服务合计 346.14 MiB。未计入集群、遥测栈、镜像服务或实验客户端。短时读数可能重复，不代表容量上限。

### 环境及复核

本机原集群缺少 Pod 证书 API。实验使用[独立 Kind 配置](substrate/kind.yaml)启用证书功能。Substrate v1.0.1 的 atelet 无法识别仓库默认 runsc release-20261123.1 报告的 ARM64 特性 `dit`。两侧因此统一使用上游 v7 的 gVisor 包，按 SHA-256 核验并由实验 RustFS 提供。Kubernetes v1.35.0 拒绝了 `kubectl-ate proxy` 的证书请求，客户端改用 kubelet 投射的 Pod 证书，保留路由器双向认证。

[实验配置及摘要](substrate/records/setup.json)和[第一批](substrate/records/golden.jsonl)、[第二批](substrate/records/cold.jsonl)、[空闲采样](substrate/records/idle.jsonl)均可离线复核。使用 Python 3.11+ 标准库：

```sh
python3 -B experiments/substrate/summarize.py
python3 -B -m unittest experiments.substrate.test_summary
```

[实测入口](substrate/run.py)针对预置的实验集群，未自动安装集群或两套管理器。按[上游 Kind 安装说明](https://github.com/agent-substrate/substrate/blob/v1.0.1/docs/get-started/quickstart.md)使用 gVisor、Agentgateway 和 `atenet-client` 身份。按 Local 的 gVisor 配置部署 OpenSandbox，使用 19314 端口转发 Server，并在 `ate-system` 提供只限实验的 `ail-comparison` Secret（键为 `api-key`）。[客户端](substrate/client.yaml)只需测试镜像里的 Python 和 Pillow。根据 [Dockerfile](substrate/Dockerfile) 构建 `ail-substrate-bench:ab2`，向节点和测试镜像仓库提供同一镜像。创建 `ail-runtime` 命名空间和同名 atespace，配置[工作池](substrate/pool.yaml)，将[模板](substrate/template.yaml)中的占位符替换为带摘要的镜像引用。第二份模板命名为 `bench-cold`，设置 `snapshotConfig.goldenSnapshotConfig.mode=GOLDEN_SNAPSHOT_MODE_DISABLED`。每批使用 `--pairs 12 --template bench-v2` 或 `--pairs 12 --template bench-cold` 及 `--key-file` 指定实验密钥文件。运行需要 httpx、kubectl 和 kubectl-ate。该实验只验证固定负载，未测试并发上限、恶意代码或完整 Agent 工作流。

## 由 kagent 托管 Pi

2026-12-15 在独立的 ARM64 Kind v1.35.0 集群上，kagent 1.0.1 通过自定义 Harness 启动 Pi Agent Core 0.83.0。实验部署了 kagent 控制器、PostgreSQL 和一个 Substrate 1.0.0 的 gVisor Worker。原集群的两个演示继续自行管理 Pi 进程。

**范围。** [适配器](kagent_pi/adapter/main.go)复用 kagent 官方 Go 启动过程和私有 A2A 服务。每轮创建一个[Pi 子进程](kagent_pi/turn.mjs)，只提供一个只读工具，读取打包进镜像的 [checkout 端口及就绪副本数快照](kagent_pi/checkout.json)。Pi 不持有 kubeconfig。运行时使用占位凭据，Substrate 网关向指定目的地注入 HiRoute 凭据。实验使用本机 HTTP 地址，未接入 MCP，未实时读写 Kubernetes。

**结果。** 控制器报告模板快照已就绪。4 个独立托管任务均完成，包括同会话追问和两次 CLI 调用。每次都记录到 2 次 HiRoute 模型调用和 1 次工具读取，识别出探针端口 8081、容器服务端口 8080。相同消息 ID 的首条 A2A 请求重发后，任务 ID、上下文 ID 和回复相同。同一上下文的新消息获得新任务 ID。[验证记录](kagent_pi/records/smoke.json)单列了独立模式的测试。这验证了会话路由，尚未证明工具只执行一次或 Pi 能跨轮记忆。

[试用脚本](kagent_pi/try.sh)只访问 Colima 的 `hiroute-k8s` 中的独立集群 `ail-kagent-pi`，使用临时 kubeconfig 和回环端口转发。第二条命令会创建会话并调用已配置的模型，可能计费。

```sh
experiments/kagent_pi/try.sh status
experiments/kagent_pi/try.sh ask
```

复建时参考[独立 Kind 配置](substrate/kind.yaml)及 [kagent 安装配置](kagent_pi/install/config.yaml)。CLI 试渲染值与本机缓存的 Chart 一致，实验关闭 UI 和默认 Harness。独立镜像仓库地址为 `kind-registry.ate-system.svc.cluster.local:5000`，[工作池](kagent_pi/pool.yaml)使用实验 RustFS 桶中已核验的 v7 ARM64 包。[构建脚本](kagent_pi/build.sh)依赖支持竞态检查的 Go、Docker 和已有的 ARM64 镜像 `ail-demo:pi-opensandbox`。将生成的 OCI 镜像以 `ail/pi` 提供给该仓库，在[清单](kagent_pi/agent.yaml.in)中用含 `sha256:` 的清单摘要替换 `IMAGE_DIGEST`。在 `kagent` 命名空间提供名为 `pi-hiroute` 的 Secret，键为 `OPENAI_API_KEY`。Harness 和 ModelConfig 的模型名及 URL 要保持一致。该实验需要预置以上环境。

## kagent 与 Pi 实时排障

2026-12-15，原排障入口已切换至 `pi-release`。与快照测试不同，[实时 Pi 进程](kagent_pi/live.mjs)通过[受限转发服务](kagent_pi/relay.py)发现并调用 Agentgateway 的只读工具。另一条独立鉴权的转发路径把控制台请求通过 A2A 送给 kagent。[控制台客户端](../apps/demo/ail_demo/kagent_runtime.py)核对返回的工具事件与模型用量。整轮返回后才显示工具事件，时间戳在执行端采集。每轮使用新的 Pi 子进程。

控制台独立重读 deployment、pods、events、endpoints，在新建的 OpenSandbox + gVisor 沙箱中验证，再请求回收。12 次诊断均停在人工确认，建议把探针端口从 8081 改为 8080。另从原网页入口实测，按 Trace ID 核对了 A2A 任务和三次 MCP 读取。未请求修复或重置。照片演示和原控制台保留已有状态。

| 六轮配对中位数 | 原生 Pi | kagent + Pi | 配对差中位数 |
| --- | ---: | ---: | ---: |
| 请求到等待确认，毫秒 | 7,890.5 | 8,341.5 | +913.5 |
| Agent 诊断，毫秒 | 4,633.5 | 5,022 | +451.5 |
| 沙箱校验及请求回收，毫秒 | 2,800.5 | 2,915 | +144.5 |
| 总 token | 2,368.5 | 2,359.5 | −5 |

[逐轮记录](kagent_pi/records/diagnosis.jsonl)使用相同中文问题、Pi 版本、HiRoute 模型、Agentgateway 端点和验证代码。两侧各 18 次模型调用均成功。逐轮交换顺序，计时包含 100 毫秒间隔的状态轮询。每轮先算托管减原生，再取中位数。托管路径包含跨集群转发和会话创建，模型延迟也有波动，不能把差值全部归到控制器。

[切换脚本](kagent_pi/switch.sh)修改 Service 选择器，无需重启照片应用。临时路由只分发更新后的拓扑模块。审批相关网络策略允许托管控制台访问已有的受限写入服务和 checkout，两条转发服务均无此权限。重建、复跑对照或移除测试集群前先切回原生。实测会调用模型，可能计费。

```sh
experiments/kagent_pi/switch.sh status
python3 -B experiments/kagent_pi/summary.py
PYTHONPATH=apps/demo python3 -B -m unittest experiments.kagent_pi.test_live
experiments/kagent_pi/switch.sh native
python3 -B experiments/kagent_pi/compare.py --live --pairs 6 > .out/pi-release-repeat.jsonl
experiments/kagent_pi/switch.sh managed
```

[部署脚本](kagent_pi/deploy_live.sh)依赖前述两个集群、快照试验的镜像与仓库、原节点上的演示 Pi 镜像和 kagent 集群中仓库 Pod 所用的 Python 镜像。共享 Docker 网络可解析两个控制面节点名。HTTP NodePort 32082 和 32083 各用独立随机密钥，仅适用于此私有实验环境。实际部署逐步执行，合并后的脚本仅做过语法检查。两个测试控制台通过 ConfigMap 挂载代码，重建会重置各自的内存任务。

## 三个 Agent 联合排障

2026-12-15，第三个 Demo 已在前述两个 Kind 集群上运行，可打开[本地联合排障页面](http://127.0.0.1:8088/demos/sre/)。[故障样例](sre/fixture.yaml)位于独立命名空间 `ail-sre`。inventory 监听 8080，就绪探针却访问 8081，故意保持 0/1 就绪。orders 低频发起合成 HTTP 请求，依赖 inventory 的请求返回 503，其余成功。响应和遥测来自实验环境的真实流量。原有 checkout 未改动。

[调度程序](sre/coordinator.py)并行启动三个 kagent Agent，分别创建独立 A2A 上下文。每个 [Pi 进程](sre/turn.mjs)只拥有一个与角色绑定的工具。Kubernetes 只读取指定资源，Prometheus 提供两分钟内的估计请求数，[单节点 Loki](sre/loki.yaml)返回最近至多 12 条脱敏日志。网关按角色注入独立凭据，[取证服务](sre/reader.py)不接受任意查询或资源名。第三个 Demo 使用专用 HTTP 工具接口，未经过上一个排障 Demo 的 MCP 路由。

调度程序把三方报告和结构化观测发回 Kubernetes Agent 原有的 A2A 上下文，由它进行不调用工具的复核，没有第四个 Agent。每轮新建 Pi 子进程，因此显式传递报告。证据校验检查工作负载状态、成功与失败请求、日志关联，以及结论是否提到相关服务、状态码和端口，不能保证回答中的每个判断都正确。任一调查未完成则跳过复核。页面不提供写入或修复操作。

[浏览器实测](sre/records/zh-run.json)中，三次工具读取、七次 HiRoute 模型调用共用时 8.518 秒，包含 2.255 秒复核。Prometheus 估计 503 占比为 66.86%，12 条日志样本中 8 条把 503 关联到 inventory。复核建议将探针端口改为 8080。单次数据不能用于性能对比。

[实验脚本](sre/lab.sh)需要已部署的 Pi 试验环境、镜像仓库、缓存的 ARM64 镜像、原有监控栈和共享 Docker 网络。额外工作池、Loki 和流量生成器保持运行。Loki 使用临时存储，配置 24 小时保留期。HTTP NodePort 32084、32085 使用独立凭据，仅适用于本机私有实验环境。[路由配置](sre/route.yaml)启用第三张首页卡片。控制台在内存保留最近一轮，发起调查会调用已配置模型，可能计费。

```sh
experiments/sre/lab.sh status
python3 -B -m unittest experiments.sre.test_evidence experiments.sre.test_coordinator
node --test experiments/sre/turn.test.mjs
# 在已准备的私有实验环境中部署
experiments/sre/lab.sh deploy
```
