# Demo application

The shared image serves the photo app, the OpenSandbox MCP server and the sandbox job scripts. The release install also uses it for the console, checkout fixture, Kubernetes reader and Kubernetes writer.

| Source | Responsibility |
| --- | --- |
| [web.py](ail_demo/web.py) | Demo catalog, photo UI and API, and proxy to the release console. |
| [worker.py](ail_demo/worker.py), [pipeline.py](ail_demo/pipeline.py) | Photo queue, sandbox and agent lifecycle, and observed progress. |
| [agent.py](ail_demo/agent.py), [sandboxes.py](ail_demo/sandboxes.py) | DeepSeek Harness profile and runtime, and the OpenSandbox lifecycle. |
| [pi_runtime.py](ail_demo/pi_runtime.py), [pi.mjs](ail_demo/pi.mjs) | Optional [Kind runtime](../../docs/local.md#switch-both-demos-to-pi) for both demos. Pi Agent Core runs the agent loop and Python mediates MCP calls. |
| [release_console.py](ail_demo/release_console.py), [release_tools.py](ail_demo/release_tools.py) | Release diagnosis, evidence validation and approval, plus scoped Kubernetes read and write operations. |
| [model_usage.py](ail_demo/model_usage.py), [model-usage.js](ail_demo/static/model-usage.js) | Collect per-call Harness metrics from model responses and render them on both demo pages. |
| [telemetry.py](ail_demo/telemetry.py), [static/](ail_demo/static/) | Metrics and span queries, console assets and EN / 中文 translation tables. |

See [the two demos](../../docs/demo.md) for the UI walkthrough and [implementation design](../../docs/design.md) for verification and write boundaries.

## The image step

The photo app accepts JPEG, PNG and WebP uploads up to 8 MB. The browser scales photos and re-encodes them before submission. The OpenSandbox stage normalizes the input. With no provider credentials the app uses a labeled local stub. The release workflow does not use the photo backend.

As of 2026-12-16, when Pi asks to run `finish` during an edit, the photo worker waits for that job to write the edited file before sending the MCP request. The wait counts toward the agent timeout and appears in `timings.wait` in milliseconds. If the edit fails, the worker reports the failure without sending `finish`. The sandbox keeps its seven-second check for other harnesses and out-of-order calls.

In the repository root's git-ignored `.env.local`, configure a backend:

| Backend | Settings |
| --- | --- |
| Local placeholder | Leave credentials empty, or set `AIL_IMAGE_BACKEND=stub` to force it. |
| Azure | Set `AZURE_IMAGE_ENDPOINT`, `AZURE_IMAGE_DEPLOYMENT` and `AZURE_IMAGE_KEY`. The default is one edit request per job. |
| Alibaba Model Studio (Bailian) | Set `IMAGE_API_KEY`. This is selected when Azure is absent, and can take over after an Azure failure. Set `AIL_IMAGE_FALLBACK=off` to disable the fallback. |

Apply settings with `make deploy PROFILE=local`. Provider keys are held by the application. The app calls the provider directly and records its duration in an application span when tracing is enabled. Configured providers receive the submitted photo and can bill demo jobs and the sample job in `make verify`.

See the [Local environment template](../../profiles/local/env.example) for the supported settings, and the [runbook](../../docs/runbook.md) for observed behavior. Historical adapter experiments and timings are available with `git show 30c5890:apps/demo/README.md`.

## Preview and test

In an active Python environment, from `apps/demo`:

```sh
python -m pip install -r requirements-test.txt uvicorn websockets
python -m ail_demo.simulate
```

Open the URL it prints. The simulator replays photo job states, including the guardrail drills, using local placeholder images. The release page provides a read-only topology preview.

Run `python -m pytest -q tests` from `apps/demo`. The tests use no cluster, provider keys, model, or network.
