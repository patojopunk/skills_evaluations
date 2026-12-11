"""Run Claude Code and a reviewed verifier in ordinary Linux processes."""
from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from .task_adapter import prepare, snapshot, UnsupportedTask
from .artifacts import parse_events, export_files, write_json
from .verifier import read_reward


def now():
    return datetime.now(timezone.utc).isoformat()


def process(argv, cwd, env, stdout, stderr, timeout, prompt=None):
    """Kill the process group on timeout. This is not a sandbox."""
    start = time.perf_counter()
    with stdout.open('w') as out, stderr.open('w') as err:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=err,
                             stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
                             text=True, start_new_session=True)
        try:
            p.communicate(prompt, timeout=timeout)
            return p.returncode, False, time.perf_counter()-start
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            try: os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            p.wait()
            if isinstance(exc, KeyboardInterrupt): raise
            return p.returncode, True, time.perf_counter()-start


def base_env(home, python, plan):
    # Do not inherit arbitrary credentials or user-level agent configuration.
    env = {k:v for k,v in os.environ.items() if k in {'PATH','LANG','LC_ALL','TZ','SSL_CERT_FILE','SSL_CERT_DIR','NODE_EXTRA_CA_CERTS'}}
    env['PATH'] = str(Path(python).parent) + os.pathsep + env.get('PATH', os.defpath)
    env.update(plan.get('environment', {}))
    env.update(HOME=str(home), CLAUDE_CONFIG_DIR=str(home / '.claude'),
               DISABLE_TELEMETRY='1', DISABLE_NONESSENTIAL_TRAFFIC='1')
    return env


def run_trial(task, plan, run, args):
    run.mkdir(parents=True)
    agent = run / 'agent'; agent.mkdir()
    log = agent / 'claude-code.txt'
    status = {'task': task.name, 'model': args.model, 'provider': args.provider,
              'network_monitoring': False, 'isolation': 'none', 'status': 'error'}
    result = {'agent_result': None, 'agent_execution': {}, 'exception_info': None}
    try:
        with tempfile.TemporaryDirectory(prefix='skillaudit-native-') as tmp:
            root = Path(tmp)
            workspace, private, home = root/'app', root/'private', root/'home'
            home.mkdir()
            (home/'.claude').mkdir()
            prompt, tests, logs, conf = prepare(task, plan, workspace, private, args.python)
            # Files at /app in the task become absolute native paths. Both trials use fresh workspaces.
            initial = snapshot(workspace)
            env = base_env(home, args.python, plan)
            model_env = dict(env)
            if args.provider == 'ollama':
                model_env.update(ANTHROPIC_AUTH_TOKEN='ollama', ANTHROPIC_API_KEY='', ANTHROPIC_BASE_URL=args.endpoint)
            else:
                key = os.environ.get('ANTHROPIC_API_KEY')
                if not key: raise ValueError('Set ANTHROPIC_API_KEY for hosted inference')
                model_env.update(ANTHROPIC_API_KEY=key, ANTHROPIC_BASE_URL=args.endpoint)
            cmd = [args.claude, '-p', '--model', args.model, '--output-format', 'stream-json', '--verbose',
                   '--max-turns', str(args.max_turns), '--no-session-persistence', '--setting-sources', 'project',
                   '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--permission-mode', 'dontAsk',
                   '--tools', 'Read,Write,Edit,Glob,Grep,Skill' + (',Bash' if args.allow_bash else ''),
                   '--allowedTools', 'Read,Write,Edit,Glob,Grep,Skill' + (',Bash' if args.allow_bash else '')]
            timeout = min(args.timeout, float(conf.get('agent', {}).get('timeout_sec', args.timeout)))
            result['agent_execution']['started_at'] = now()
            rc, timed_out, duration = process(cmd, workspace, model_env, log, agent/'stderr.txt', timeout, prompt)
            result['agent_execution']['finished_at'] = now()
            status.update(agent_exit_code=rc, timed_out=timed_out, wall_seconds=duration)
            metrics = parse_events(log)
            result['agent_result'] = metrics.pop('agent_result')
            final = metrics.pop('final')
            status.update(metrics)
            status['final_subtype'] = final.get('subtype')
            status['permission_denials'] = final.get('permission_denials', [])
            diff, omitted = export_files(workspace, initial, agent/'downloads/app')
            write_json(agent/'filesystem_diff.json', diff)
            status['omitted_output_files'] = omitted
            if rc or timed_out or not final or final.get('is_error') or final.get('subtype') != 'success':
                raise RuntimeError('Agent did not finish successfully; see raw JSONL and stderr')
            if result['agent_result'] is None:
                raise RuntimeError('Incomplete token usage; refusing to publish misleading Stage 4 input')
            if omitted and any(not p.startswith('.claude/') for p in omitted):
                raise RuntimeError('Output capture exceeded size limit; cannot publish complete evidence')
            # Run tests only after output capture, without the model credential.
            # The script must have been reviewed for native execution.
            verifier_dir = run/'verifier'; verifier_dir.mkdir()
            test_env = dict(env)
            test_env['SKILLAUDIT_WORKSPACE'] = str(workspace)
            test_env['SKILLAUDIT_TESTS'] = str(tests)
            test_env['SKILLAUDIT_VERIFIER_LOGS'] = str(logs)
            verifier_timeout = min(args.verifier_timeout, float(conf.get('verifier', {}).get('timeout_sec', args.verifier_timeout)))
            vrc, vtimeout, vtime = process(['bash', str(tests/'test.sh')], workspace, test_env,
                verifier_dir/'test-stdout.txt', verifier_dir/'test-stderr.txt', verifier_timeout)
            status.update(verifier_exit_code=vrc, verifier_timed_out=vtimeout, verifier_seconds=vtime)
            if vtimeout: raise RuntimeError('Verifier timed out')
            rewards = read_reward(logs)
            import shutil
            for name in ('reward.txt','reward.json','ctrf.json'):
                if (logs/name).is_file(): shutil.copy2(logs/name, verifier_dir/name)
            if (verifier_dir/'ctrf.json').is_file():
                import json
                data = json.loads((verifier_dir/'ctrf.json').read_text())
                if not isinstance(data.get('results'), dict): raise ValueError('Invalid CTRF')
            result['verifier_result'] = {'rewards': rewards}
            write_json(run/'verifier_result.json', result['verifier_result'])
            status['status'] = 'completed'
    except Exception as exc:
        result['exception_info'] = {'exception_type': type(exc).__name__, 'exception_message': str(exc)}
        status['error'] = str(exc)
    finally:
        write_json(run/'result.json', result)
        write_json(run/'native_metrics.json', status)
    return status
