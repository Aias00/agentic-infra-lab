# Jaeger

Local installs Jaeger with `TRACING=on`. The [tracing wiring](manifests/tracing-wiring.yaml) configures Agentgateway span export. The photo and release apps also export spans and query Jaeger when configured.

Deploy and verify with the same tracing switch. The [Local guide](../../docs/local.md#traces-and-metrics) shows the port-forward to Jaeger.

The tracing wiring also exposes the Jaeger UI at `/jaeger/` on the protected lab entry. The photo timeline keeps its application-timing view and adds an **Open in Jaeger** link for the current trace when tracing is enabled.
