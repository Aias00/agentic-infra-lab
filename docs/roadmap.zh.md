---
title: 未来计划
---

# 未来计划

首版交付[本地部署](local.md)及[两个演示](demo.md)。以下是后续候选方向和推进前仍需完成的验证。

| 方向 | 已有工作和证据 | 待验证 |
| --- | --- | --- |
| 云上基础设施 | 设计采用 Vultr VPC，部署 K3s 控制面和一台 L40S GPU 工作节点。`external-api`、`minimal`、`full` profile 已固定 Chart 和清单版本，并有离线渲染和检查记录。资源开通仍为占位命令，尚无 Terraform 实现。 | 在干净环境中开通资源并应用 profile，验证目标集群的节点、网络边界、GPU 访问及两个演示的完整调用链。 |
| 自托管推理与 GPU 共享 | 云上 profile 规划了 vLLM 语言模型服务、vLLM-Omni 图像服务、HAMi GPU 分配和 llm-d Endpoint Picker 路由。Local profile 可单独启动 llm-d 模拟池，用合成 token 与延迟观察路由决策。 | 在真实 GPU 中运行固定版本的模型，验证驱动和设备接入，用真实推理重做负载测试。以实际资源开销和延迟复核图像、语音模型选择。 |
| 沙箱运行时及管理器 | 已部署基线是 gVisor。本地脚本接受 `runc` 供比对。Kata 需要支持嵌套虚拟化的节点，OrbStack 自动化入口会拒绝该选项。2026-12-14，在 ARM64 Kind 上用 gVisor [对比了两个沙箱管理器](opensandbox-vs-agent-sandbox.zh.md)，覆盖启动、文件、命令、回收、出站和空闲开销。Kata 和 Agent Substrate 有早期探测或选型记录。 | 针对每个替代方案单独验证完整工作流、出站隔离和资源开销。 |
| Agent 平台 | `full` profile 保留 kagent 和其 Agent Substrate 依赖的独立集成。`make deploy-kagent PROFILE=full` 使用当前 kubeconfig 上下文，属于实验安装路径。 | 验证 kagent 管理的工作负载能否正确路由模型和工具、执行访问策略并记录追踪。 |
| 持久化上下文 | PowerContext 和 seekdb 有清单和 Harness 接入设计。本地节点没有预先构建并导入未发布的镜像时会跳过 PowerContext。两个演示均不依赖它。 | 构建 arm64 镜像并部署，验证不同 Agent 任务之间的上下文写入和读取。 |
| 可观测性及并发 | 当前演示使用网关和应用遥测。早期设计还研究了 Agent Substrate、采集器及推理侧埋点替代方案。其他图像适配器也有不同程度的本地运行或模拟记录。 | 为各候选栈验证端到端指标和 span。测量并发任务的延迟、资源使用与恢复情况，并和 Local 基线对照。 |

## 云上候选架构

早期设计将集群服务放在控制节点，将推理放在 L40S 工作节点。`external-api` 探索通过外部服务访问推理，`minimal` 添加 GPU 推理，`full` 再加 kagent。自托管路径由 Agentgateway、llm-d Endpoint Picker 以及 vLLM 或 vLLM-Omni 组成。Chart 和清单的固定版本见 [versions.yaml](../versions.yaml)。

2026-11-27 的容量设计给两份 Qwen3-4B 副本各分配 11 GiB，给 FLUX.2 [klein] 4B 图像编辑分配 18 GiB，给 Whisper 分配 3 GiB，合计 43 GiB。这是纸面预算，采用前需测量实际可用显存、冷启动、KV cache 容量及负载重叠时的峰值。早期设计也考虑过将图像服务调用移到 Agentgateway，由网关持有服务密钥。该路径仍需验证协议兼容性和追踪。

## 实验验收

- **GPU 共享和路由。** 验证请求实际落到哪个副本，记录混合推理负载下的吞吐量和尾延迟，观察高压下的资源限额是否生效。
- **沙箱隔离。** 用相同负载比较 gVisor、Kata 和 runc，测量启动、回收、资源使用和出站策略。替换管理器与替换运行时分别验证。
- **上下文连续性。** 验证 Agent 写入后，后续任务能否读取同一段上下文。记录耗时和上下文服务不可用时的行为。

早期部署对比、兼容性矩阵、沙箱与可观测性选型和云上详细设计仍可在 Git 中查阅。其中的状态、版本和数据对应当时的方案或探测。

```sh
git show 30c5890:docs/deployment-options.zh.md
git show 30c5890:docs/compatibility.zh.md
git show 30c5890:docs/sandbox-options.zh.md
git show 30c5890:docs/observability-options.zh.md
git show 30c5890:docs/design.zh.md
git show 30c5890:docs/roadmap.zh.md
```

[对外摘要](../site/roadmap.md)
