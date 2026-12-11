# Native Stage 3: Claude Code without Harbor or Docker

This additive extension preserves the original **utility** scenario generator (Stage 1), task generator (Stage 2), and judge/scorer (Stage 4). It adds a sequential native execution backend for reviewed, trusted tasks. It is not a replacement for the original dynamic security pipeline.

```text
Stage 1: original utility_generate (Anthropic API)
  -> utility_scheme.json
Stage 2: original utility_generate (Claude Code CLI)
  -> paired Harbor-format task packages (Dockerfiles remain untouched)
Stage 3: NEW execute_batch_native (Python + Claude Code CLI)
  -> reviewed task adapter -> fresh without-Skill and with-Skill workspaces
  -> same model endpoint -> verifier -> compatible run records
Stage 4: original run_utility_judge (Anthropic API)
  -> skill_report.json + utility_judge_summary.json
```

## Safety and scope

**Only run trusted Skills, generated test packages and reviewed scripts on a dedicated non-privileged development account.** Native execution is not sandboxed. Bash, Python and verifier processes can read or alter the machine, access credentials and use the network. A fresh HOME, working directory and strict MCP configuration reduce accidental contamination; they are not security boundaries. The original Stage 2 also invokes Claude Code with permission bypass, so review and trust input Skills before Stage 2. Do not use this backend for untrusted marketplace uploads or adversarial security probes. Docker/Harbor can remain installed and used for those workloads if appropriately hardened.

This release supports **one sequential utility pair per scenario**, Linux/WSL2, Claude Code headless execution, Anthropic or Ollama endpoints, and manually reviewed task material mappings. It intentionally does not interpret arbitrary Dockerfiles, install dependencies automatically, support MCP/sidecars, enforce network policy, or run dynamic security tasks. Unsupported packages must be adapted manually or run with the original backend. The Stage 4 scoring code and its existing limitations are unchanged.

## 1. Install

Use Python 3.12 or later and a recent Claude Code CLI in WSL2/Linux. From the updated repository root:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-native.txt
# Stage 2 also requires jq; install using your distribution's package manager.
claude --version
jq --version
python -m skills_eval.task_execute.execute_batch_native --help
python -m unittest discover -s tests_native -v
```

Install Claude Code following https://code.claude.com/docs/en/setup if necessary. The native requirements file is an alternative to `pip install -e .`, because upstream's pyproject includes a pinned Harbor git dependency. Run all modules from the repository root. The upstream pyproject is unchanged. Existing users can continue using the original installation if they want both backends.

## 2. Prepare configuration and Skills

The original config currently defines the following paths. Use a **fresh** root for each evaluation batch to avoid stale schemes, task packages, judge results and trial names. This also allows repeated trials or different models to be compared as independent batches, without changing the original collector.

```bash
export SKILLAUDIT_ROOT="$PWD/native-runs/batch-001"
export OUTPUT="$SKILLAUDIT_ROOT/merge_output/selected_output_cc_claude"
export JOBS="$SKILLAUDIT_ROOT/merge_output/jobs_cc/cc_claude4"
mkdir -p "$SKILLAUDIT_ROOT/dataset/supplement/example/marketplace"
# Copy a trusted Skill directory into the expected category/owner layout.
cp -a /absolute/path/to/my-skill "$SKILLAUDIT_ROOT/dataset/supplement/example/marketplace/"
# Required by the original API-based Stages 1 and 4.
read -rsp 'Anthropic API key: ' ANTHROPIC_API_KEY; echo
export ANTHROPIC_API_KEY
```

Stage 2 uses the existing Claude Code CLI configuration; ensure that it can connect to its intended model before running. Leave the Stage 1 and Stage 4 hosted API configuration as-is. The native Stage 3 provider options are scoped to its subprocesses and do not modify your global Claude Code settings. Using Ollama for Stage 3 **does not** make the original Stages 1, 2 and 4 fully local. If you later want those stages local, that is a separate configuration/code change.

## 3. Run the existing stages 1 and 2

```bash
python -m skills_eval.task_scheme.utility_generate
python -m skills_eval.task_generate.utility_generate --workers 1
```

Inspect the output, including `utility_scheme.json`, `instruction.md`, `environment/Dockerfile`, `task.toml`, `tests/`, and both Skill packages. Do not continue with unresolved `NEEDS_HUMAN.md` files. The original generator is not modified. Confirm that each pair differs only by the Skill under `environment/skills/`.

## 4. Review native task preparation

```bash
python -m skills_eval.task_execute.execute_batch_native --prepare-review
```

This writes `$SKILLAUDIT_ROOT/native-review.json` with one entry per discovered utility pair, fingerprints of both packages, and empty approval fields. It performs no LLM calls or shell execution. Review each Dockerfile and map its required material copies, provision the reviewed packages into your venv, inspect the test scripts, and ensure the task works in native execution. Set `approved` to true only after review. The template contains real fingerprints; do not replace them with example strings. Any change to a task requires a new review template. To regenerate, rename the previous review file or use `--review-file` with a new path.

Example fields for a package with `COPY materials /app/materials`:

```json
{
  "approved": true,
  "copies": [
    {"source": "materials", "destination": "materials"}
  ],
  "environment": {"TZ": "UTC"},
  "rewrite_files": ["tests/test.sh", "tests/test_state.py"],
  "review_notes": "Reviewed Dockerfile, scripts and data; dependencies installed; no sidecars or unsafe host operations.",
  "verifier_mode": "shell"
}
```

Merge these fields into the existing task entry; preserve its `fingerprints` field. Copy mappings are relative to `environment/` and the temporary workspace. For a single file `COPY data.csv /app/input.csv`, use `{"source":"data.csv","destination":"input.csv"}`. No mapping is needed for the Skill: the runner copies the full `environment/skills/` tree into `.claude/skills/` only in the with-Skill workspace. The baseline must have an empty Skill directory. File bytes, including scripts and assets, are preserved.

The runner translates known container path literals in the task prompt and explicitly listed text files: `/app`, `/app/skills`, `/tests`, `/logs/verifier`, `/opt/venv/bin/python` and `/opt/venv/bin/python3`. It never runs Docker `RUN` statements. Add `workspace/<file>` to `rewrite_files` for a reviewed input text/script that requires translation. Do not list binary files or Skill files. Review relative paths, hardcoded locations, interpreter shebangs, package versions and any test requirements. Absolute paths in the Skill itself are not rewritten; a Skill that requires container-only paths is not supported as-is. Prompt paths become distinct temporary paths per trial, which may cause minor token differences. Review must confirm the translation preserves the task semantics.

**Verifier caveat:** Upstream's common generated `test.sh` installs `curl`, uv and pytest inside the container. Do not execute those setup commands on your host. Before approving, adapt the generated verifier files in both task packages identically to use already installed tools, retaining the same assertions and reward behavior. This is a per-task adaptation of Stage 2 output, not a change to the Stage 2 source code. For pytest, you may install reviewed dependencies in advance, for example:

```bash
python -m pip install 'pytest==8.4.1' 'pytest-json-ctrf==0.3.5'
```

A native-friendly test entrypoint might be:

```bash
#!/usr/bin/env bash
pytest --ctrf /logs/verifier/ctrf.json /tests/test_state.py -rA
if [ "$?" -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
```

Make the changes **before** generating the fingerprint template or regenerate afterward. Preserve original packages separately if you need exact Harbor reproducibility. The runner also provides `SKILLAUDIT_WORKSPACE`, `SKILLAUDIT_TESTS`, and `SKILLAUDIT_VERIFIER_LOGS` to the verifier. The test scripts must not rely on model credentials (not intentionally passed to verifier). A reward of zero is valid and is not an infrastructure failure. A missing reward or timed-out verifier is an error. The runner copies a real CTRF report if produced, never fabricates one. Original Stage 4 does not directly score the verifier reward; it judges evidence using the generated evaluation criteria.

Check that approvals and package fingerprints match:

```bash
python -m skills_eval.task_execute.execute_batch_native --check
```

This validates review metadata and basic package structure, not dependency availability, safe behavior, or semantic equivalence. It does not execute anything.

## 5. Run native Stage 3

### Hosted Anthropic model

```bash
python -m skills_eval.task_execute.execute_batch_native \
  --provider anthropic --model claude-sonnet-4-6 \
  --trusted-tasks --allow-bash
```

### Ollama local model

Ensure Ollama is reachable from WSL2 and that the selected model supports tool calling and sufficient context for Claude Code. Example model (not a validated recommendation for all Skills):

```bash
ollama pull qwen3-coder:30b
curl http://localhost:11434/api/tags
python -m skills_eval.task_execute.execute_batch_native \
  --provider ollama --endpoint http://localhost:11434 \
  --model qwen3-coder:30b --trusted-tasks --allow-bash
```

If Ollama is hosted on Windows rather than WSL2, change the endpoint to the reachable host address if necessary. Do not expose the model endpoint publicly. See https://docs.ollama.com/integrations/claude-code for compatibility details.

`--allow-bash` is explicit: omit it for read/write-only tasks. The runner uses `dontAsk` permission mode and a small allowlist, not `--dangerously-skip-permissions`. With Bash enabled, the process can execute commands as your user. Tools requiring network or external services are not automatically provisioned. Claude Code version and managed policies may affect the allowed tools and Skill discovery. Use the same version and settings for both conditions; inspect the captured `system` initialization events, tool calls and permission denials. The fresh per-trial HOME avoids importing your personal Skills and configuration. API-key-based hosted execution is required; personal OAuth login is not automatically inherited.

Other flags: `--max-turns 30`, `--timeout 600`, `--verifier-timeout 600`, `--claude /path/to/claude`, `--python /path/to/venv/bin/python`, `--output-dir`, `--job-dir`, `--review-file`. Original task timeout values also bound execution. No concurrency is provided in this initial backend. The job directory must be empty. The default is aligned with the original Stage 4 config. For custom output/job paths, update the original `JudgeConfig` paths accordingly or use the default layout.

## 6. Run the existing Stage 4

Proceed only after Stage 3 exits with status 0 and `native_batch_summary.json` confirms all pairs completed. Stage 4 reads the default job tree without invoking Harbor:

```bash
python -m skills_eval.task_judge.run_utility_judge --skip-missing-wo
```

Results: `$OUTPUT/<skill>/skill_report.json`, `$OUTPUT/<skill>/judges/`, `$OUTPUT/utility_judge_summary.json`.

Use a new batch root for reruns. Upstream Stage 4 caches per-scenario judge results and the collector selects the first matching run directory, so mixing old and new trials produces misleading results. Do not reuse prior judge outputs. Failed native pairs are preserved outside the job tree and not published for scoring; fix failures and rerun in a fresh root. This conservative behavior means native reports exclude infrastructure failures, so use the native summary to report attempted/completed pairs separately.

## 7. Artifacts and metric mapping

```text
$JOBS/
  native_batch_summary.json
  <task_id>_wo_skills/
    result.json                     # timestamps, inclusive input/cache/output tokens, exception
    native_metrics.json             # raw usage, tool count, message count, timings, status
    agent/
      claude-code.txt               # original Claude Code JSONL (parser's existing fallback)
      stderr.txt
      filesystem_diff.json
      downloads/app/                # created/modified files only
    verifier/
      reward.txt or reward.json
      ctrf.json                     # if actually generated
      test-stdout.txt
      test-stderr.txt
    verifier_result.json
  <task_id>_wi_skills/               # equivalent structure
```

| Metric | Source |
|---|---|
| Utility and pass rate gain | Existing Stage 4 judgment and scoring |
| Skill activation | Existing parser recognizes `Skill` calls in raw JSONL; native metadata also records observed calls |
| Tokens | Claude Code terminal result usage, not summed stream fragments |
| Agent latency | Python monotonic wall time plus UTC timestamps for Stage 4 |
| Tool calls | Distinct observed tool-use IDs |
| LLM calls | Observed assistant message IDs are a proxy, not a reliable request count |
| Verifier reward | Real shell verifier output |
| Output evidence | Changed files and filesystem diff |
| Network activity | Not measured; network log intentionally absent |

Anthropic usage semantics: inclusive input = uncached input + cache reads + cache creation; cache tokens = cache reads; Stage 4 then subtracts cache reads. Local/provider-specific accounting must be confirmed against actual CLI output before comparing providers. Missing any required token field causes a trial error rather than silently filling zero. Native output capture is capped at 50 MB; omitted non-Skill output is treated as a trial error. Binary outputs are copied, but the original parser may not interpret them correctly. The raw logs may contain sensitive data; secure the artifacts and remember that hosted Stage 4 sends evidence to its judge API. No CPU/GPU metrics, marketplace UX score, portability aggregation or new scoring formulas are introduced by this initial extension.

## 8. Files added and validation

- `skills_eval/task_execute/execute_batch_native.py`: CLI, paired task discovery, review and sequential execution, failure handling.
- `skills_eval/task_execute/native/task_adapter.py`: reviewed material mappings, path translation, package fingerprinting and fresh workspaces.
- `skills_eval/task_execute/native/experiment_runner.py`: Claude Code subprocess, controlled environment, timeouts, verifier execution.
- `skills_eval/task_execute/native/artifacts.py`: Claude JSONL usage/tool extraction and filesystem evidence.
- `skills_eval/task_execute/native/verifier.py`: validate actual reward files.
- `requirements-native.txt`: upstream Python dependency list excluding Harbor.
- `tests_native/test_native.py`: synthetic Stage 2 task packages and fake Claude CLI; no model or Docker needed.

The upstream sources, task-generation prompts and score calculations are not replaced. The overlay installer adds this documentation to the original README. Local tests cover review enforcement, package changes, paired Skill placement, real shell verifier execution, successful and zero rewards, token normalization, missing token failure, and stale job directories. **Live Claude Code/Ollama and upstream Stage 4 interoperability have not been executed in the development environment.** Validate with one trusted Skill, inspect both trial artifacts, then run the actual upstream judge. Compare against a reference Harbor trial if available.

Sources inspected: https://github.com/SkillAudit/skillaudit (main); `skills_eval/config.py`, `core/judge_collector.py`, `core/run_record_parser.py`, `task_generate/utility_generate.py`, `task_generate/system_prompt_utility_task_generation.md`, `task_execute/execute_batch_utility.py`, `task_judge/judge_logic.py`, `task_judge/run_utility_judge.py`, and `pyproject.toml`. Claude Code CLI flags: https://code.claude.com/docs/en/cli-reference. Upstream may change; the overlay was developed against the publicly viewable source, not a pinned checkout.
