---
title: Jaeger
---

# Jaeger

Local 在设置 `TRACING=on` 时安装 Jaeger。[追踪配置](manifests/tracing-wiring.yaml)配置 Agentgateway 的 span 导出。配置 Jaeger 后，照片和发布应用也会导出 span 并查询追踪。

部署和验证使用同一追踪开关。Jaeger 的端口转发见[本地指南](../../docs/local.zh.md#追踪和指标)。

追踪配置还会在受保护的实验入口下提供 `/jaeger/` 页面。照片时间轴保留应用自身的计时视图，启用追踪后会为当前 trace 增加“在 Jaeger 中打开”入口。
