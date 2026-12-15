"""Run paired live diagnostics, without requesting a repair or reset."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

# Measure inside the app Pod, excluding kubectl startup and response transfer.
PROBE = """
import time, json, httpx
client = httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False, timeout=10)
before = client.get('/state').raise_for_status().json()
assert not before.get('busy') and before['sandbox_backend'] == 'opensandbox'
question = "请诊断 checkout 发布未就绪的原因，列出关键证据和建议，不要执行修复。"
start = time.monotonic()
ack = client.post('/actions/diagnose', json={'question': question, 'language': 'zh'},
                  headers={'X-Release-Console': '1'}).raise_for_status().json()
while time.monotonic() - start < 260:
    state = client.get('/state').raise_for_status().json()
    if state['trace'] != ack['trace']:
        raise RuntimeError('Another request interrupted the benchmark')
    if not state.get('busy') and state['state'] != 'diagnosing':
        state['elapsed_ms'] = round(1000 * (time.monotonic() - start))
        print(json.dumps(state))
        break
    time.sleep(0.1)
else:
    raise TimeoutError('Diagnosis timed out')
"""


def measurement(data, arm, index, pos):
    if (data['harness'] != {'native': 'pi', 'managed': 'kagent-pi'}[arm]
            or data['model_gateway'] != 'hiroute' or data['sandbox_backend'] != 'opensandbox'):
        raise ValueError('Unexpected deployment settings')
    times = {r['kind']: r['ms'] for r in data['timeline'] if r['state'] == 'done'}
    tools = [r for r in data['timeline'] if r['kind'] == 'agent_tool' and r['state'] == 'done']
    report = data.get('report') or {}
    proposal = data['proposal'] or {}
    usage = data['model_usage']
    ports = [proposal.get('before'), proposal.get('after')]
    success = (data['state'] == 'awaiting_confirmation' and ports == [8081, 8080]
               and {'deployment', 'pods', 'events'} <= {r['operation'] for r in tools}
               and report.get('probe_mismatch') and report.get('probe_failure_event')
               and report.get('ready_endpoints') == 0 and bool(data['sandbox_id'])
               and {'execute', 'dispose'} <= times.keys() and not data.get('result'))
    return dict(round=index, position=pos, arm=arm, state=data['state'], verified=bool(success),
                elapsed_ms=data['elapsed_ms'], diagnosis_ms=times.get('diagnose'),
                snapshot_ms=times.get('snapshot'), sandbox_ms=times.get('sandbox'),
                tools=[r['operation'] for r in tools], tool_ms=[r['ms'] for r in tools],
                calls=len(usage), successful_calls=sum(bool(r.get('ok')) for r in usage),
                tokens=sum(r['total_tokens'] for r in usage) if usage and all('total_tokens' in r for r in usage) else None,
                proposal=ports, retried='retry' in times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True, help='Send real requests to HiRoute')
    parser.add_argument('--pairs', type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error('expected at least one pair')
    os.environ.update(DOCKER_CONTEXT='colima-hiroute-k8s', KIND_EXPERIMENTAL_PROVIDER='docker')
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / 'config'
        path.write_bytes(subprocess.check_output(['kind', 'get', 'kubeconfig', '--name', 'hiroute-k8s']))
        kubectl = ['kubectl', '--kubeconfig', str(path), '--context', 'kind-hiroute-k8s', '-n', 'demo']
        selector = subprocess.check_output(kubectl + ['get', 'service', 'release-console',
                                                      '-o', 'jsonpath={.spec.selector.app}'], text=True)
        if selector != 'release-console':
            raise SystemExit('Switch the live demo to native before benchmarking the two test consoles.')
        for i in range(args.pairs):
            order = ['native', 'managed'] if i % 2 == 0 else ['managed', 'native']
            for pos, arm in enumerate(order):
                response = subprocess.check_output(kubectl + ['exec', '-i', 'deploy/pi-release-' + arm,
                                                             '--', 'python', '-'], input=PROBE, text=True, timeout=285)
                result = measurement(json.loads(response), arm, i, pos)
                print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
