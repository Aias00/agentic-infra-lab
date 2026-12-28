---
title: 演示应用
---

# 演示应用

共用镜像运行照片应用、OpenSandbox MCP 服务和沙箱任务脚本。发布演示也使用它运行控制台、checkout 工作负载、Kubernetes 读取服务和写入服务。

| 源码 | 职责 |
| --- | --- |
| [web.py](ail_demo/web.py) | 演示目录、照片页面及 API，并代理到发布控制台。 |
| [worker.py](ail_demo/worker.py)、[pipeline.py](ail_demo/pipeline.py) | 照片队列、沙箱与 Agent 生命周期、实际运行进度。 |
| [agent.py](ail_demo/agent.py)、[sandboxes.py](ail_demo/sandboxes.py) | DeepSeek Harness profile 和运行时、OpenSandbox 生命周期。 |
| [pi_runtime.py](ail_demo/pi_runtime.py)、[pi.mjs](ail_demo/pi.mjs) | 两个演示可选的 [Kind 运行时](../../docs/local.zh.md)。Pi Agent Core 执行 Agent 循环，Python 转发 MCP 调用。 |
| [release_console.py](ail_demo/release_console.py)、[release_tools.py](ail_demo/release_tools.py) | 发布诊断、证据校验、修复确认，以及受限的 Kubernetes 读写。 |
| [model_usage.py](ail_demo/model_usage.py)、[model-usage.js](ail_demo/static/model-usage.js) | 从模型响应采集 Harness 逐轮指标，并在两个演示页面渲染。 |
| [telemetry.py](ail_demo/telemetry.py)、[static/](ail_demo/static/) | 指标与 span 查询、页面资源和中英文字符串表。 |

界面操作见[两个演示](../../docs/demo.md)，验证和写入边界见[实现设计](../../docs/design.md)。

## 图像步骤

照片应用接受不超过 8 MB 的 JPEG、PNG 和 WebP。浏览器先缩放并重新编码照片，再提交。OpenSandbox 阶段规范化原图。没有图像服务凭证时，应用生成带标记的本地占位图。发布流程不使用图像后端。

自 2026-12-16 起，Pi 在编辑期间请求 `finish` 时，照片应用会等当前任务把成图写入沙箱，再向 MCP 发送请求。等待时间计入 Agent 超时，并以毫秒记录在 `timings.wait`。编辑失败时，应用直接报告失败，不发送 `finish`。其他 Harness 和提前发起的调用仍使用沙箱中的 7 秒等待保护。

在仓库根目录下的 Git 忽略文件 `.env.local` 中配置后端：

| 后端 | 设置 |
| --- | --- |
| 本地占位图 | 留空凭证，或用 `AIL_IMAGE_BACKEND=stub` 强制选择。 |
| Azure | 设置 `AZURE_IMAGE_ENDPOINT`、`AZURE_IMAGE_DEPLOYMENT` 和 `AZURE_IMAGE_KEY`。默认每个任务发送一次编辑请求。 |
| 阿里云百炼 | 设置 `IMAGE_API_KEY`。未配置 Azure 时使用，也可以在 Azure 失败后接手。通过 `AIL_IMAGE_FALLBACK=off` 禁用回退。 |

执行 `make deploy PROFILE=local` 应用配置。密钥由照片应用保管。应用直接调用外部服务，启用追踪后以应用 span 记录调用耗时。启用真实服务后，它会收到提交的照片，演示任务和 `make verify` 的示例任务都可能计费。

可用设置见 [Local 环境模板](../../profiles/local/env.example)，已观察到的行为见[运行手册](../../docs/runbook.md)。其他图像适配器的实验和历史耗时可用 `git show 30c5890:apps/demo/README.zh.md` 查阅。

## 预览和测试

在当前 Python 环境中，从 `apps/demo` 运行：

```sh
python -m pip install -r requirements-test.txt uvicorn websockets
python -m ail_demo.simulate
```

打开模拟器打印的地址。模拟器用本地占位图播放照片任务和防护演练的各个状态。发布页提供只读的调用拓扑预览。

在 `apps/demo` 下执行 `python -m pytest -q tests` 运行测试。测试不需要集群、服务凭证、模型或网络。
