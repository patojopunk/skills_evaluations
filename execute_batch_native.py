"""Stage 3 native utility runner. Run with python -m skills_eval.task_execute.execute_batch_native."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from .native.task_adapter import discover, review_template, validate_pair, UnsupportedTask
from .native.artifacts import write_json
from .native.experiment_runner import run_trial


def parser():
    root = Path(os.environ.get('SKILLAUDIT_ROOT', Path(__file__).resolve().parents[2]))
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-dir', type=Path, default=root/'merge_output/selected_output_cc_claude')
    p.add_argument('--job-dir', type=Path, default=root/'merge_output/jobs_cc/cc_claude4')
    p.add_argument('--review-file', type=Path, default=root/'native-review.json')
    p.add_argument('--prepare-review', action='store_true', help='Write task fingerprints and blank review plans; no execution')
    p.add_argument('--check', action='store_true', help='Check approved plans; no execution')
    p.add_argument('--trusted-tasks', action='store_true', help='Acknowledge native code execution risk')
    p.add_argument('--allow-bash', action='store_true', help='Allow Claude to execute shell commands for reviewed tasks')
    p.add_argument('--provider', choices=['anthropic','ollama'], default='anthropic')
    p.add_argument('--endpoint', default=None)
    p.add_argument('--model', default=None)
    p.add_argument('--claude', default='claude')
    p.add_argument('--python', default=sys.executable, help='Interpreter for approved dependencies')
    p.add_argument('--max-turns', type=int, default=30)
    p.add_argument('--timeout', type=float, default=600)
    p.add_argument('--verifier-timeout', type=float, default=600)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        pairs = discover(args.output_dir)
        if args.prepare_review:
            if args.review_file.exists(): raise ValueError('Review file exists; choose a new path')
            write_json(args.review_file, {k:review_template(v) for k,v in pairs.items()})
            print(f'Wrote review template for {len(pairs)} pairs: {args.review_file}')
            return 0
        plans = json.loads(args.review_file.read_text())
        if set(plans) != set(pairs): raise ValueError('Review file must cover exactly the discovered pairs')
        for key, pair in pairs.items(): validate_pair(pair, plans[key])
        if args.check:
            print(f'Validated {len(pairs)} reviewed task pairs (not runtime compatibility)')
            return 0
        if not args.trusted_tasks: raise ValueError('Native execution requires --trusted-tasks')
        if os.name != 'posix': raise ValueError('Native backend requires Linux/WSL2 or POSIX')
        if min(args.timeout,args.verifier_timeout,args.max_turns) <= 0: raise ValueError('Timeouts and max turns must be positive')
        args.claude = shutil.which(args.claude) or ''
        if not args.claude: raise ValueError('Claude Code not found on PATH')
        args.python = str(Path(args.python).absolute())
        if not Path(args.python).is_file(): raise ValueError('Invalid --python interpreter')
        args.endpoint = args.endpoint or ('http://localhost:11434' if args.provider == 'ollama' else 'https://api.anthropic.com')
        args.model = args.model or ('qwen3-coder:30b' if args.provider == 'ollama' else 'claude-sonnet-4-6')
        if args.provider == 'anthropic' and not os.environ.get('ANTHROPIC_API_KEY'): raise ValueError('Set ANTHROPIC_API_KEY')
        if args.job_dir.exists() and (not args.job_dir.is_dir() or any(args.job_dir.iterdir())):
            raise ValueError('Job directory must be empty; archive previous runs to avoid stale matches')
        args.job_dir.mkdir(parents=True, exist_ok=True)
        # Failed trials stay outside the job tree to avoid accidental judging.
        staging = Path(tempfile.mkdtemp(prefix=args.job_dir.name+'-native-evidence-', dir=args.job_dir.parent))
        summary = {'model':args.model,'provider':args.provider,'evidence_dir':str(staging),'pairs':{}}
        for key, pair in pairs.items():
            statuses = {}
            for condition in ('wo','wi'):
                task = pair[condition]
                print(f'Running {task.name}', flush=True)
                statuses[condition] = run_trial(task, plans[key], staging/task.name, args)
            summary['pairs'][key] = statuses
            # Publish only complete pairs. A zero verifier reward is valid evidence.
            if all(s['status']=='completed' for s in statuses.values()):
                for task in pair.values(): shutil.copytree(staging/task.name, args.job_dir/task.name)
            write_json(args.job_dir/'native_batch_summary.json', summary)
        failures = [k for k,v in summary['pairs'].items() if any(s['status']!='completed' for s in v.values())]
        print(f'Completed {len(pairs)-len(failures)}/{len(pairs)} pairs. Evidence: {staging}')
        if failures:
            print('Failed pairs (do not run Stage 4 until resolved): '+', '.join(failures), file=sys.stderr)
        return int(bool(failures))
    except (OSError, ValueError, KeyError, TypeError, UnsupportedTask) as exc:
        print(f'Native runner: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
