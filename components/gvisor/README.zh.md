---
title: gVisor
---

# gVisor

gVisor 是 Local 部署中 OpenSandbox Pod 的默认运行时。bootstrap 在 OrbStack 虚拟机中安装 `runsc` 和 containerd shim。[runtimeclass.yaml](manifests/runtimeclass.yaml) 注册对应 handler，[OpenSandbox values](../opensandbox/runtime-gvisor.yaml) 选择它。

`make verify PROFILE=local` 检查沙箱能否启动及使用预期运行时。完整检查见[本地部署](../../docs/local.md)。

[runc 与 gVisor 的实测对比](../../docs/gvisor-vs-runc.zh.md)记录了两种沙箱管理器下的启动、文件操作和空闲开销。
