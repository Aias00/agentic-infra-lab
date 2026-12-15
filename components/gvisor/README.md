# gVisor

gVisor is the default runtime for OpenSandbox pods in the Local deployment. The native bootstrap installs `runsc` and the containerd shim inside the OrbStack VM. [runtimeclass.yaml](manifests/runtimeclass.yaml) registers the handler, and the [OpenSandbox values](../opensandbox/runtime-gvisor.yaml) select it.

`make verify PROFILE=local` checks that a sandbox can start and uses the expected runtime. See [Local deployment](../../docs/local.md) for the full check.

The [runc and gVisor comparison](../../docs/gvisor-vs-runc.md) covers startup, file operations and idle costs under two sandbox managers.
