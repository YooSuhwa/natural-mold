"""Rules the GitHub Actions workflows must keep, checked on the parsed YAML.

A rule looks for commands and conditions, never for step names, positions or shard counts, and
returns the places that break it. DEFECTS puts one broken setting at a time into a copy of the
real workflows, so a rule that stops noticing its defect fails here.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.script_modules import load_module

type Block = dict[str, Any]
type Workflows = dict[str, Block]
type Rule = Callable[[Workflows], list[str]]

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTSIDE_REQUIRED_CHECKS = {"coverage-ratchet"}
SECRET = re.compile(r"\$\{\{[^}]*\bsecrets\b(?!\.GITHUB_TOKEN\b)")
TEST_RUNNER = (
    r"(?:pytest|vitest|playwright|test:e2e|run_coverage_gate|repeat_new_tests"
    r"|run-research-search-e2e)"
)
RUN_AGAIN = re.compile(rf"\|\|.*{TEST_RUNNER}(?:\.(?:py|sh))?(?![\w./-])")
RETRY = re.compile(
    r"\b(?:retries|retry|reruns)\b\W{0,4}[1-9]"
    r"|\b(?:retries|retry)\s*:(?!\s*(?:0\b|executionPolicy\.retries\b))"
)
IGNORED_FAILURE = re.compile(
    r"\|\|\s*(?:(?:true|echo|printf|exit 0)\b|:(?!\w))"
    r"|\|\|\s*\{(?:(?!\bexit\b|=\$\?)[\s\S])*?[;\n]\s*\}"
    r"|\bset \+e\b(?![\s\S]*\bexit \"?\$)"
)
EVENT_VALUE = re.compile(
    r"\$\{\{(?:(?!\}\})[\s\S])*\bgithub(?:\.(?:event|head_ref|ref|ref_name)\b|\s*[\[)])"
)
IGNORES_EARLIER_FAILURES = re.compile(r"(?:always|cancelled|failure)\(\)")
AFTER_FAILURE = r"(?:always|!cancelled)\(\)(?: && steps\.[\w-]+\.outcome != 'skipped')?"

WATCH = "ci-watch.yml"
NIGHTLY = "nightly-e2e.yml"
SLOW_TESTS = "nightly-tests.yml"
SECURITY = "security.yml"
PR_FORMAT = "pr-format.yml"
READS_CODEQL = r'python3 scripts/codeql_results\.py "\$RUNNER_TEMP/codeql-results"'
LOOKS_UP_DEPENDENCIES = r'python3 scripts/new_dependencies\.py "\$BASE" "\$HEAD"'
LOOKS_FOR_SECRETS = (
    r"docker run [^|;&]*\bghcr\.io/gitleaks/gitleaks@sha256:[a-f0-9]{64} [^|;&]*"
    r'git /repo [^|;&]*--redact [^|;&]*--log-opts="\$BASE\.\.\$HEAD"\s*'
)
EVERY_COMMIT = {
    "BASE": "${{ github.event.pull_request.base.sha || github.event.before }}",
    "HEAD": "${{ github.event.pull_request.head.sha || github.sha }}",
}
MORE_PERMISSIONS = {
    WATCH: {"contents": "read", "actions": "read", "checks": "read", "issues": "write"},
    NIGHTLY: {"contents": "read", "actions": "read"},
}
MAY_WRITE = {
    "ci.yml:coverage-ratchet": {"contents": "write", "issues": "write", "pull-requests": "read"}
}
WATCHED = ("ci.yml", NIGHTLY, SLOW_TESTS)
FROM_MAIN = {
    "github.event.workflow_run.event != 'pull_request'",
    "github.event.workflow_run.head_branch == 'main'",
    "github.event.workflow_run.head_repository.full_name == github.repository",
}
ONE_TURN_PER = (
    "github.event.workflow_run.workflow_id",
    "github.event.workflow_run.event == 'pull_request'",
)

SCRIPTED_E2E = r"test:e2e:scripted"
RESEARCH_E2E = r"run-research-search-e2e\.sh"
E2E_LANES = rf"{SCRIPTED_E2E}|{RESEARCH_E2E}"
E2E_LIMIT = load_module("e2e_runner_environment").CI_TIME_LIMIT_MINUTES
LIVE_E2E = r"test:e2e:live"
E2E_CHECK = r"check-isolation-cleanup\.py --print-artifact-metadata .*>> \"\$GITHUB_OUTPUT\""
POSTGRES_LANE = r"run-isolated-postgres-tests\.sh"
SLOWED_UNIT_TESTS = r"pytest .*-p tests\.slow_mode --slow=\$\{\{ matrix\.slow \}\} .*matrix\.tests"
SHUFFLED_VITEST = (
    r"vitest .*--sequence\.shuffle\.files .*--sequence\.seed=\$\{\{ github\.run_number"
)
SLOWED_FOLDERS = {"tests/authz", "tests/rooms", "tests/agent_runtime"}
UPLOAD = r"^actions/upload-artifact@"
FULL_HISTORY = r"actions/checkout@.*\"fetch-depth\": 0"
PINNED_NODE = r"actions/setup-node@.*\"node-version-file\": \"\.node-version\""
PYTHON_PACKAGES = r"uv sync --frozen"

RUN_ONCE_IN_CI = (
    r"check_changed_python_types\.py --base",
    r"run-isolated-command\.sh .*run_coverage_gate\.py backend .*--shard .*matrix\.shard",
    r"combine_backend_coverage\.py",
    r"run_coverage_gate\.py frontend .*--shard .*matrix\.shard",
    r"combine_frontend_coverage\.py",
    rf"{POSTGRES_LANE} .*matrix\.shard",
    r"repeat_new_tests\.py",
    SCRIPTED_E2E + r" --project=scripted-full .*\$\{flows\[@\]\}",
)
PREPARATION = {
    r"run_coverage_gate\.py|repeat_new_tests\.py|tests\.slow_mode": (
        FULL_HISTORY,
        PINNED_NODE,
        PYTHON_PACKAGES,
        r"bun install --frozen-lockfile",
    ),
    rf"combine_backend_coverage\.py|{POSTGRES_LANE}": (FULL_HISTORY, PYTHON_PACKAGES),
    r"resolve_quality_base\.py|coverage_ratchet\.py": (FULL_HISTORY,),
    SHUFFLED_VITEST: (PINNED_NODE, PYTHON_PACKAGES, r"bun install --frozen-lockfile"),
    r"combine_frontend_coverage\.py": (
        FULL_HISTORY,
        PINNED_NODE,
        r"bun install --frozen-lockfile",
    ),
    r"test:e2e:": (PINNED_NODE, r"playwright install .*chromium", r"lint:e2e-skips"),
    RESEARCH_E2E: (
        PINNED_NODE,
        PYTHON_PACKAGES,
        r"bun install --frozen-lockfile",
        r"skill-inspector/prepare-ci\.sh",
        r"playwright install .*chromium",
    ),
}
FAST_CHECKS = {check.name for check in load_module("pre_push_checks").CHECKS}
COUNTED_ONCE = load_module("ci_flake_report").SHARDS_OF_COLLECTING_JOB
POSTGRES_SHARDS = list(load_module("postgres_shards").SHARDS)
NOT_A_CI_STEP = {"docs", "rooms", "runtime-dependencies", "prettier"}
SHOWS_FIXES = r"pre_push_checks\.py --fixes >> \"\$GITHUB_STEP_SUMMARY\""
EVIDENCE_AFTER_FAILURE = {
    SCRIPTED_E2E: (
        E2E_CHECK,
        rf"{UPLOAD}.*artifact_scope == 'manifest-only'",
        rf"{UPLOAD}.*artifact_scope == 'full'",
    ),
    POSTGRES_LANE: (
        r"check-isolation-cleanup\.py (?!--)",
        r"check-isolation-cleanup\.py --discover",
    ),
}
AFTER_A_MERGE = "!cancelled() && !needs.tested.outputs.run"
ONCE_A_DAY = "github.event_name != 'push'"
RUNS_ITS_ROW = (
    r"matrix\.specs[\s\S]*e2e-shard\.mjs \$\{\{ matrix\.shard \}\}"
    r"[\s\S]*--project=\$\{\{ matrix\.project \}\} .*\$specs$"
)
SHARD_CHECK = r"e2e-shard\.mjs --check"
LEFT_OUT_BY_THE_SHARDS = {
    ("scripted-full", ""): {
        "e2e/independent-chat-jobs.spec.ts",
        "e2e/gateway-models-routes.spec.ts",
        "e2e/gateway-models-lifecycle.spec.ts",
        "e2e/gateway-models-lease-write.spec.ts",
        "e2e/gateway-usage.spec.ts",
        "e2e/gateway-usage-private.spec.ts",
        "e2e/gateway-usage-builder.spec.ts",
        "e2e/gateway-usage-room.spec.ts",
    },
    ("scripted-smoke", ""): {"e2e/account-mail.spec.ts"},
}
DAILY_SPECS = {
    ("scripted-full", "E2E_PROTECTED_HTTPS"): {
        "e2e/protected-files.spec.ts",
        "e2e/gateway-controls-new-company.spec.ts",
    },
    ("scripted-protected-webkit", "E2E_PROTECTED_HTTPS"): {"e2e/protected-files.spec.ts"},
    ("scripted-full", "E2E_CHAT_GOAL_NOTIFICATIONS"): {
        "e2e/chat-goal-approval-notification.spec.ts",
        "e2e/chat-goal-notifications.spec.ts",
        "e2e/chat-goal-steer-notice.spec.ts",
    },
    ("scripted-full", "E2E_ORG_AUTHZ"): {"e2e/a11y/org-authz-axe.spec.ts"},
}


def _load_workflows() -> Workflows:
    workflows = {}
    for path in sorted((REPO_ROOT / ".github/workflows").glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        triggers = workflow.pop(True, None) or workflow["on"]
        workflow["on"] = {triggers: None} if isinstance(triggers, str) else triggers
        workflows[path.name] = workflow
    return workflows


def _required_checks() -> set[str]:
    ruleset = json.loads((REPO_ROOT / ".github/rulesets/required-ci.json").read_text("utf-8"))
    return {
        check["context"]
        for rule in ruleset["rules"]
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    }


def _jobs(workflows: Workflows) -> Iterator[tuple[str, Block]]:
    for name, workflow in workflows.items():
        for job_id, job in workflow["jobs"].items():
            yield f"{name}:{job_id}", job


def _needs(job: Block) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def _condition(block: Block) -> str:
    return str(block.get("if", "")).removeprefix("${{").removesuffix("}}").strip()


def _text(step: Block) -> str:
    """Return the shell text without comments, or the action with its condition and options."""
    if "uses" in step:
        return f"{step['uses']} {json.dumps([step.get('if'), step.get('with')])}"
    joined = re.sub(r"\\\n\s*", "", step.get("run", ""))
    return "\n".join(line for line in joined.splitlines() if not line.lstrip().startswith("#"))


def _name(block: Block) -> str:
    return block.get("name") or _text(block) or "the whole job"


def _steps(job: Block, pattern: str) -> list[int]:
    return [i for i, step in enumerate(job["steps"]) if re.search(pattern, _text(step))]


def workflows_only_read_the_repository(workflows: Workflows) -> list[str]:
    """The job that pushes higher coverage floors may write, but only after a push to main."""
    problems = [
        f"{name} must limit every job to {allowed} and not use pull_request_target"
        for name, workflow in workflows.items()
        for allowed in [MORE_PERMISSIONS.get(name, {"contents": "read"})]
        if workflow.get("permissions") != allowed or "pull_request_target" in workflow["on"]
    ]
    jobs = dict(_jobs(workflows))
    problems += [
        f"{label} may set only these permissions: {MAY_WRITE.get(label, 'none')}"
        for label in jobs.keys() | MAY_WRITE.keys()
        if jobs.get(label, {}).get("permissions") != MAY_WRITE.get(label)
    ]
    problems += [
        f"{label} may write, so it must not run for a pull request"
        for label in jobs.keys() & MAY_WRITE.keys()
        if _condition(jobs[label]) != "github.event_name == 'push'"
    ]
    if workflows["ci.yml"]["on"].get("push") != {"branches": ["main"]}:
        problems.append(
            "ci.yml must run for pushes to main only, because one of its jobs may write"
        )
    return problems


def the_watch_reports_main_only(workflows: Workflows) -> list[str]:
    """A fork can call its branch main too, so the branch filter of the trigger is not enough.

    Only one run can wait for its turn, so a pull request must not wait in the place of main.
    """
    watch = workflows[WATCH]
    watched = set(watch["on"]["workflow_run"]["workflows"])
    names = {workflow.get("name") for workflow in workflows.values()}
    problems = [
        f"{WATCH} waits for {name}, but no workflow has that name" for name in watched - names
    ]
    problems += [
        f"nobody hears about a failure of {name} on main"
        for name in WATCHED
        if workflows[name]["name"] not in watched
    ]
    if set(watch["on"]) != {"workflow_run"}:
        problems.append(f"{WATCH} must start only when another workflow has ended")
    turns = watch.get("concurrency", {})
    if turns.get("cancel-in-progress") or any(
        part not in turns.get("group", "") for part in ONE_TURN_PER
    ):
        problems.append(f"{WATCH} must finish the runs of a workflow one after the other")
    for job_id, job in watch["jobs"].items():
        problems += [
            f"{WATCH}:{job_id} must also require {part}"
            for part in FROM_MAIN - set(_condition(job).split(" && "))
        ]
        if any({"ref", "repository"} & set(step.get("with", {})) for step in job["steps"]):
            problems.append(f"{WATCH}:{job_id} may run code that is not on main")
    return problems


def event_values_stay_out_of_shell_lines(workflows: Workflows) -> list[str]:
    return [
        f"{label} must pass the event value through env in: {_name(step)}"
        for label, job in _jobs(workflows)
        for step in job["steps"]
        if EVENT_VALUE.search(step.get("run", ""))
    ]


def live_model_only_by_hand(workflows: Workflows) -> list[str]:
    problems = []
    for name, workflow in workflows.items():
        shared = copy.deepcopy(workflow)
        steps = [step for job in shared["jobs"].values() for step in job.pop("steps")]
        live = [step for step in steps if re.search(LIVE_E2E, _text(step))]
        readers = [step for step in steps if SECRET.search(json.dumps(step))]
        if live and set(workflow["on"]) != {"workflow_dispatch"}:
            problems.append(f"{name} calls the real model without a person starting it")
        if SECRET.search(json.dumps(shared)):
            problems.append(f"{name} shares a secret with a whole job")
        if len(readers) > 1 or any(step not in live for step in readers):
            problems.append(f"{name} reads a secret outside the single {LIVE_E2E} step")
    return problems


def e2e_files_leave_only_after_the_check(workflows: Workflows) -> list[str]:
    problems = []
    for label, job in _jobs(workflows):
        if not (executions := _steps(job, r"test:e2e:")):
            continue
        checks = [i for i in _steps(job, E2E_CHECK) if i > executions[-1]]
        if not checks or not _steps(job, UPLOAD):
            problems.append(f"{label} must check its E2E files and then upload them")
        for i in _steps(job, UPLOAD):
            if not checks or i < checks[0]:
                problems.append(f"{label} uploads E2E files before the redaction and cleanup check")
                continue
            check, upload = job["steps"][checks[0]], job["steps"][i]
            result, condition = f"steps.{check.get('id')}", _condition(upload)
            directory = f"${{{{ {result}.outputs.artifact_directory }}}}"
            paths = set(upload["with"]["path"].split("\n")) - {""}
            if IGNORES_EARLIER_FAILURES.search(condition) and (
                f"{result}.outcome == 'success'" not in condition or "||" in condition
            ):
                problems.append(f"{label} uploads E2E files that the check rejected")
            read = {path for path in paths if path.endswith(".json") and path in check["run"]}
            if not paths <= {directory, *read}:
                problems.append(f"{label} uploads E2E files that the check did not read")
            if directory in paths and f"{result}.outputs.artifact_scope == 'full'" not in condition:
                problems.append(f"{label} uploads a directory that the check did not approve")
            if "artifact_scope == 'full'" in condition and directory not in paths:
                problems.append(f"{label} leaves out the directory that the check approved")
            if upload["with"].get("if-no-files-found") != "error":
                problems.append(f"{label} must fail when an E2E upload finds no files")
            if "retention-days" not in upload["with"]:
                problems.append(f"{label} keeps E2E files without a limit")
    return problems


def checks_are_never_softened(workflows: Workflows) -> list[str]:
    problems = []
    for label, job in _jobs(workflows):
        for block in (job, *job["steps"]):
            text = _text(block)
            piped = "| tee" in text and "pipefail" not in text and block.get("shell") != "bash"
            if block.get("continue-on-error") or IGNORED_FAILURE.search(text) or piped:
                problems.append(f"{label} ignores a failure in: {_name(block)}")
    return problems


def every_job_decides_a_required_check(workflows: Workflows) -> list[str]:
    parts = [workflows.get(name, {}).get("jobs", {}) for name in ("ci.yml", SECURITY, PR_FORMAT)]
    jobs = {job_id: job for part in parts for job_id, job in part.items()}
    if len(jobs) < sum(map(len, parts)):
        return ["required check names must be unique"]
    required = _required_checks()
    reported = {job.get("name", job_id) for job_id, job in jobs.items()}
    problems = [f"no job reports the required check {name}" for name in required - reported]
    covered = set(required)
    for name in required & jobs.keys():
        job, needs = jobs[name], _needs(jobs[name])
        covered.update(needs)
        allowed = {"!cancelled()"} if needs else {""}
        if not needs and _steps(job, SCRIPTED_E2E):
            allowed.add("github.event_name == 'pull_request'")
        if _condition(job) not in allowed:
            problems.append(f"{name} may pass by being skipped or fail on a cancelled run")
        steps = [_text(step) for step in job["steps"] if "if" not in step]
        lines = {line for text in steps for line in text.splitlines()}
        problems += [
            f"{name} needs {need}, so a step without a condition must run this line: {line}"
            for need in needs
            if (line := f'test "${{{{ needs.{need}.result }}}}" = success') not in lines
        ]
    loose = jobs.keys() - covered
    problems += [
        f"{job_id} decides no required check: add it to the needs of one, "
        "or to OUTSIDE_REQUIRED_CHECKS in this file"
        for job_id in sorted(loose - OUTSIDE_REQUIRED_CHECKS)
    ]
    problems += [
        f"{job_id} now decides a required check: remove it from OUTSIDE_REQUIRED_CHECKS"
        for job_id in sorted(OUTSIDE_REQUIRED_CHECKS - loose)
    ]
    return problems


def required_security_checks(workflows: Workflows) -> list[str]:
    security = workflows.get(SECURITY)
    if not security or security["on"] != workflows["ci.yml"]["on"]:
        return ["security.yml must run on the same pull requests and main commits as CI"]
    required = _required_checks()
    problems = []
    jobs = workflows["ci.yml"]["jobs"] | security["jobs"]
    coverage = jobs.get("codeql-language", {}).get("strategy", {}).get("matrix", {})
    if not {"python", "javascript-typescript", "actions"} <= set(coverage.get("language", [])):
        problems.append("CodeQL must include Python, JS/TS and Actions")
    for name in ("codeql", "dependency-review", "secret-hygiene"):
        if name not in required:
            problems.append(f"{name} must be required by .github/rulesets/required-ci.json")
    for job, action in (
        ("codeql-language", "github/codeql-action/init"),
        ("codeql-language", "github/codeql-action/analyze"),
    ):
        configured = jobs.get(job, {})
        steps = [
            step
            for step in configured.get("steps", [])
            if re.fullmatch(rf"{re.escape(action)}@[a-f0-9]{{40}}", step.get("uses", ""))
            and "if" not in step
        ]
        if "if" in configured or not steps:
            problems.append(f"{job} must always run a pinned {action}")
    last = jobs.get("codeql-language", {}).get("steps", [{}])[-1]
    if "if" in last or not re.fullmatch(READS_CODEQL, last.get("run", "")):
        problems.append("codeql-language must end by reading every result")
    for job, command, duty in (
        ("dependency-review", LOOKS_UP_DEPENDENCIES, "look up every dependency the change adds"),
        (
            "secret-hygiene",
            LOOKS_FOR_SECRETS,
            "scan every commit of the change with a pinned image",
        ),
    ):
        configured = jobs.get(job, {"steps": [{}]})
        step = configured["steps"][-1]
        if (
            "if" in configured
            or "if" in step
            or step.get("env") != EVERY_COMMIT
            or not re.fullmatch(command, _text(step))
            or not _steps(configured, FULL_HISTORY)
        ):
            problems.append(f"{job} must {duty}")
    return problems


def edited_descriptions_are_checked_again(workflows: Workflows) -> list[str]:
    """A description changes without a push, and a push needs its own result."""
    wanted = {"opened", "edited", "reopened", "synchronize"}
    if set(workflows[PR_FORMAT]["on"]["pull_request"]["types"]) >= wanted:
        return []
    return [f"{PR_FORMAT} must run when a pull request is {', '.join(sorted(wanted))}"]


def every_commit_on_main_is_tested(workflows: Workflows) -> list[str]:
    """A waiting run is replaced by the next one of its group even when nothing is cancelled."""
    concurrency = workflows["ci.yml"]["concurrency"]
    problems = []
    if concurrency["group"] != (
        "ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}"
    ):
        problems.append("ci.yml must group pull requests by branch and main by commit")
    if concurrency["cancel-in-progress"] != "${{ github.event_name == 'pull_request' }}":
        problems.append("ci.yml must cancel earlier runs of pull requests only")
    return problems


def retried_tests_count_as_failures(workflows: Workflows) -> list[str]:
    problems = []
    for label, job in _jobs(workflows):
        for step in job["steps"]:
            tests = [line for line in _text(step).splitlines() if re.search(TEST_RUNNER, line)]
            if "retry" in step.get("uses", "") or any(
                RETRY.search(line) or RUN_AGAIN.search(line) for line in tests
            ):
                problems.append(f"{label} retries a failed test in: {_name(step)}")
    return problems


def every_job_has_a_time_limit(workflows: Workflows) -> list[str]:
    """GitHub cancels a job at its limit, and then no log names the test that was running."""
    problems = [
        f"{label} has no timeout-minutes"
        for label, job in _jobs(workflows)
        if not isinstance(job.get("timeout-minutes"), int)
    ]
    problems += [
        "slow tests must reach a time limit of their own ten minutes before the job does"
        for job in workflows[SLOW_TESTS]["jobs"].values()
        for i in _steps(job, r"\b(?:pytest|vitest)\b")
        if job["steps"][i].get("timeout-minutes", 360) + 10 > job.get("timeout-minutes", 0)
    ]
    for label, job in _jobs(workflows):
        for i in _steps(job, E2E_LANES):
            whole = job.get("timeout-minutes", 0)
            step = job["steps"][i].get("timeout-minutes", whole)
            if i in _steps(job, SCRIPTED_E2E) and step < E2E_LIMIT + 10:
                problems.append(
                    f"{label} must give Playwright its {E2E_LIMIT} minutes and ten more"
                )
            if label.startswith(NIGHTLY) and whole < step + 10:
                problems.append(f"{label} must stop its E2E step ten minutes before the job")
    return problems


def ci_runs_each_gate_once(workflows: Workflows) -> list[str]:
    ci = workflows["ci.yml"]
    problems = []
    if set(ci["on"]) != {"pull_request", "push"}:
        problems.append("ci.yml must run on pull requests and pushes only")
    for command in RUN_ONCE_IN_CI:
        found = [job["steps"][i] for job in ci["jobs"].values() for i in _steps(job, command)]
        if len(found) != 1 or _condition(found[0]) not in {"", "!cancelled()"}:
            problems.append(f"ci.yml must run {command} once and unconditionally")
    return problems


def fast_checks_all_report(workflows: Workflows) -> list[str]:
    """One run shows every failed fast check and how to fix it."""
    jobs = workflows["ci.yml"]["jobs"]
    ids = {step.get("id") for job in jobs.values() for step in job["steps"]}
    problems = [
        f"no step of ci.yml has the id {name}, so its fix is never shown"
        for name in sorted(FAST_CHECKS - NOT_A_CI_STEP - ids)
    ]
    for job_id, job in jobs.items():
        checks = [i for i, step in enumerate(job["steps"]) if step.get("id") in FAST_CHECKS]
        if not checks:
            continue
        problems += [
            f"{job_id} hides the result of {_name(step)} when an earlier check fails"
            for step in job["steps"][checks[0] + 1 : checks[-1] + 1]
            if _condition(step) != "!cancelled()"
        ]
        fixes = [job["steps"][i] for i in _steps(job, SHOWS_FIXES) if i > checks[-1]]
        if not any(_condition(step) == "failure()" for step in fixes):
            problems.append(f"{job_id} does not show how to fix its failed checks")
    return problems


def lanes_are_prepared_first(workflows: Workflows) -> list[str]:
    problems = []
    for label, job in _jobs(workflows):
        script = "\n".join(_text(step) for step in job["steps"])
        for lane, preparations in PREPARATION.items():
            if found := re.search(lane, script):
                problems += [
                    f"{label} runs {found[0]} before a step that matches {preparation}"
                    for preparation in preparations
                    if not re.search(preparation, script[: found.start()])
                ]
    return problems


def shard_results_are_merged(workflows: Workflows) -> list[str]:
    problems = [
        f"{label} hides the other failures when one row fails"
        for label, job in _jobs(workflows)
        if "matrix" in job.get("strategy", {}) and job["strategy"].get("fail-fast") is not False
    ]
    jobs = workflows["ci.yml"]["jobs"]
    for job_id, job in jobs.items():
        merges = [
            i < len(other["steps"]) - 1
            for other in jobs.values()
            if job_id in _needs(other)
            for i in _steps(other, r"^actions/download-artifact@")
        ]
        if "matrix" in job.get("strategy", {}) and not any(merges):
            problems.append(f"nothing checks the combined results of the {job_id} shards")
    return problems


def every_postgres_shard_runs(workflows: Workflows) -> list[str]:
    rows = _job(workflows, POSTGRES_LANE)["strategy"]["matrix"]["shard"]
    if rows == POSTGRES_SHARDS:
        return []
    return [f"the PostgreSQL shards are {POSTGRES_SHARDS} in postgres_shards.py, not {rows}"]


def the_report_counts_a_failed_shard_once(workflows: Workflows) -> list[str]:
    jobs = workflows["ci.yml"]["jobs"]
    return [
        f"SHARDS_OF_COLLECTING_JOB in ci_flake_report.py must say that {job_id} collects {shards}"
        for job_id, job in jobs.items()
        for shards in _needs(job)
        if "matrix" in jobs[shards].get("strategy", {}) and COUNTED_ONCE.get(job_id) != shards
    ]


def _runs_after_failure(step: Block) -> bool:
    """Accept only a condition that a failed lane meets; an upload may also wait for its check."""
    matches = re.search if "uses" in step else re.fullmatch
    return bool(matches(AFTER_FAILURE, _condition(step)))


def failed_lanes_leave_evidence(workflows: Workflows) -> list[str]:
    problems = []
    for label, job in _jobs(workflows):
        for lane, evidence in EVIDENCE_AFTER_FAILURE.items():
            executions = _steps(job, lane)
            for pattern in evidence if executions else ():
                after = [job["steps"][i] for i in _steps(job, pattern) if i > executions[-1]]
                if not after or not all(_runs_after_failure(step) for step in after):
                    problems.append(f"{label} skips {pattern} when {lane} fails")
    return problems


def _covered(rows: list[Block], wanted: dict[tuple[str, str], set[str]]) -> list[str]:
    return [
        f"no E2E row runs {spec} in {project} {switch}".rstrip()
        for (project, switch), specs in wanted.items()
        for spec in sorted(
            specs.difference(
                *(
                    row.get("specs", [])
                    for row in rows
                    if row["project"] == project
                    and row["controls"] == ({switch: "1"} if switch else {})
                )
            )
        )
    ]


def nightly_covers_every_target(workflows: Workflows) -> list[str]:
    """A merge runs the whole suite, and a night adds the other browser and the switches."""
    nightly = workflows[NIGHTLY]
    problems = []
    if set(nightly["on"]) != {"push", "schedule", "workflow_dispatch"} or (
        nightly["on"]["push"] != {"branches": ["main"]}
    ):
        problems.append("scripted E2E must run after every merge, every night and on request only")
    turns = nightly["concurrency"]
    if turns["cancel-in-progress"] or not all(
        part in turns["group"] for part in ("github.event_name", "github.ref")
    ):
        problems.append("a run on main must not wait for a run by hand, or be stopped by another")
    rows: dict[str, list[Block]] = {AFTER_A_MERGE: [], ONCE_A_DAY: []}
    for job in nightly["jobs"].values():
        for i in _steps(job, SCRIPTED_E2E):
            step = job["steps"][i]
            if _condition(job) not in rows or "if" in step:
                problems.append("scripted E2E skips some of its rows")
                continue
            rows[_condition(job)] += job["strategy"]["matrix"]["include"]
            if step.get("env") != "${{ matrix.controls }}" or not re.search(
                RUNS_ITS_ROW, _text(step)
            ):
                problems.append("scripted E2E ignores the switches or specs of its rows")
            if any(
                _condition(nightly["jobs"][need]) != "github.event_name == 'schedule'"
                for need in _needs(job)
            ):
                problems.append("a merge may find its own run and skip the suite")
    if not any(
        _condition(job) == AFTER_A_MERGE and "if" not in job["steps"][i]
        for job in nightly["jobs"].values()
        for i in _steps(job, RESEARCH_E2E)
    ):
        problems.append("no merge upgrades the Deep Research skill and searches with it")
    shards = [row["shard"] for row in rows[AFTER_A_MERGE] if "shard" in row]
    if not shards or sorted(shards) != [f"{n}/{len(shards)}" for n in range(1, len(shards) + 1)]:
        problems.append(f"the shards {shards} do not make up the whole suite")
    if any(not row.get("specs") and not row.get("shard") for row in sum(rows.values(), [])):
        problems.append("an E2E row without specs or a shard repeats the whole suite")
    problems += _covered(rows[AFTER_A_MERGE], LEFT_OUT_BY_THE_SHARDS)
    return problems + _covered(rows[ONCE_A_DAY], DAILY_SPECS)


def listed_specs_exist(workflows: Workflows) -> list[str]:
    """Playwright runs the other files and stays green when one of the listed files is gone."""
    return [
        f"{name} lists {spec}, which is not in frontend/"
        for name, workflow in workflows.items()
        for spec in sorted(set(re.findall(r"\be2e/[\w/-]+\.spec\.ts\b", json.dumps(workflow))))
        if not (REPO_ROOT / "frontend" / spec).is_file()
    ]


def e2e_shards_are_compared(workflows: Workflows) -> list[str]:
    """The last job turns red for a test that no shard ran and for a job that was stopped."""
    jobs = workflows[NIGHTLY]["jobs"]
    lanes = {job_id for job_id, job in jobs.items() if _steps(job, E2E_LANES)}
    for job in jobs.values():
        checks = _steps(job, SHARD_CHECK)
        results = [_text(step) for step in job["steps"] if _condition(step) in {"", "!cancelled()"}]
        lines = {line for text in results for line in text.splitlines()}
        if (
            checks
            and lanes <= set(_needs(job))
            and _condition(job) == "!cancelled()"
            and _condition(job["steps"][checks[0]]) == "needs.suite.result != 'skipped'"
            and all(
                f'[[ "${{{{ needs.{lane}.result }}}}" =~ ^(success|skipped)$ ]]' in lines
                for lane in lanes
            )
        ):
            return []
    return ["the last E2E job must compare the shards and read the result of every other job"]


def nightly_tests_run_slowed_and_shuffled(workflows: Workflows) -> list[str]:
    nightly = workflows[SLOW_TESTS]
    problems = []
    if set(nightly["on"]) != {"schedule", "workflow_dispatch"}:
        problems.append("the slow tests must run every night and on request only")
    detector = nightly["jobs"].get("guardrail-regression", {})
    checks = [
        step
        for step in detector.get("steps", [])
        if "test_guardrail_input.py::test_pinned_input_detection_count" in step.get("run", "")
    ]
    if not checks or any(
        "if" in block or block.get("continue-on-error") for block in [detector, *checks]
    ):
        problems.append("the nightly detector baseline must run and fail on fewer detections")
    missing = {(slow, folder) for slow in ("delays", "pauses") for folder in SLOWED_FOLDERS}
    shuffled = False
    for job in nightly["jobs"].values():
        slowed, vitest = _steps(job, SLOWED_UNIT_TESTS), _steps(job, SHUFFLED_VITEST)
        if any("if" in block for block in (job, *(job["steps"][i] for i in slowed + vitest))):
            problems.append("the slow tests skip some of their rows")
        shuffled = shuffled or bool(vitest)
        if slowed:
            rows = job["strategy"]["matrix"]["include"]
            missing -= {(row["slow"], test) for row in rows for test in row["tests"].split()}
    problems += [f"no night runs {folder} with {slow}" for slow, folder in sorted(missing)]
    if not shuffled:
        problems.append("no night runs the Vitest files in another order")
    return problems


def _job(workflows: Workflows, pattern: str) -> Block:
    return next(job for _, job in _jobs(workflows) if _steps(job, pattern))


def _step(workflows: Workflows, pattern: str) -> Block:
    job = _job(workflows, pattern)
    return job["steps"][_steps(job, pattern)[0]]


def _smoke_upload(workflows: Workflows) -> Block:
    return _step(workflows, rf"{UPLOAD}.*artifact_scope == 'full'")


def _watch_job(workflows: Workflows) -> Block:
    return _job({WATCH: workflows[WATCH]}, r"ci_watch\.py")


def _pull_request_types(workflows: Workflows) -> list[str]:
    return workflows[PR_FORMAT]["on"]["pull_request"]["types"]


def _ratchet(workflows: Workflows) -> Block:
    return _job(workflows, r"coverage_ratchet\.py")


def _nightly_job(workflows: Workflows, pattern: str) -> Block:
    return _job({NIGHTLY: workflows[NIGHTLY]}, pattern)


def _nightly_step(workflows: Workflows) -> Block:
    return _step({NIGHTLY: workflows[NIGHTLY]}, SCRIPTED_E2E)


def _slowed_rows(workflows: Workflows) -> list[Block]:
    return _job(workflows, SLOWED_UNIT_TESTS)["strategy"]["matrix"]["include"]


def _nightly_rows(workflows: Workflows) -> list[Block]:
    return [
        row
        for job in workflows[NIGHTLY]["jobs"].values()
        if _steps(job, SCRIPTED_E2E)
        for row in job["strategy"]["matrix"]["include"]
    ]


def _merge_rows(workflows: Workflows) -> list[Block]:
    return _nightly_job(workflows, SCRIPTED_E2E)["strategy"]["matrix"]["include"]


def _drop_row(workflows: Workflows, spec: str) -> None:
    rows = _merge_rows(workflows)
    rows.remove(next(row for row in rows if spec in row.get("specs", [])))


def _edit(step: Block, pattern: str, replacement: str, key: str = "run") -> None:
    step[key], count = re.subn(pattern, replacement, step[key])
    assert count, (pattern, step)


def _remove(workflows: Workflows, lane: str, pattern: str) -> None:
    job = _job(workflows, lane)
    del job["steps"][_steps(job, pattern)[0]]


ALWAYS = {"if": "${{ always() }}"}
MAIN_ONLY = {"if": "github.event_name == 'push'"}
PULL_REQUEST_ONLY = {"if": "github.event_name == 'pull_request'"}
SECRET_ENV = {"env": {"E2E_LLM_API_KEY": "${{ secrets.E2E_LLM_API_KEY }}"}}
ONE_PULL_REQUEST = {"continue-on-error": "${{ github.event.pull_request.number == 300 }}"}
READS_UNIT = r"(?m)^test .*needs\.backend-unit\.result"
TYPE_CHECK = r"run pyright"
UNIT_TESTS = r"uv run pytest"

DEFECTS: dict[Rule, dict[str, Callable[[Workflows], object]]] = {
    workflows_only_read_the_repository: {
        "default permissions": lambda w: w["ci.yml"].pop("permissions"),
        "job may write": lambda w: _job(w, TYPE_CHECK).update(permissions="write-all"),
        "forks run with secrets": lambda w: w["ci.yml"]["on"].update(pull_request_target=None),
        "watch may change code": lambda w: w[WATCH]["permissions"].update(contents="write"),
        "watch cannot ask why a job stopped": lambda w: w[WATCH]["permissions"].pop("checks"),
        "tests may write issues": lambda w: w["ci.yml"]["permissions"].update(issues="write"),
        "ratchet may do more": lambda w: _ratchet(w)["permissions"].update(actions="write"),
        "ratchet for pull requests": lambda w: _ratchet(w).pop("if"),
        "ratchet after a failure": lambda w: _ratchet(w).update(ALWAYS),
        "ratchet from any branch": lambda w: w["ci.yml"]["on"].update(push=None),
        "ratchet removed": lambda w: w["ci.yml"]["jobs"].pop("coverage-ratchet"),
    },
    the_watch_reports_main_only: {
        "started by a pull request": lambda w: w[WATCH]["on"].update(pull_request=None),
        "runs of pull requests": lambda w: _edit(
            _watch_job(w), r"\S+\.event != 'pull_request' && ", "", "if"
        ),
        "other branches": lambda w: _edit(
            _watch_job(w), r"\S+\.head_branch == 'main' && ", "", "if"
        ),
        "other repositories": lambda w: _edit(_watch_job(w), r" && \S+\.full_name == .*", "", "if"),
        "conditions skipped": lambda w: _edit(_watch_job(w), r"$", " || success()", "if"),
        "name no workflow has": lambda w: w[WATCH]["on"]["workflow_run"]["workflows"].append("E2E"),
        "nightly not watched": lambda w: w[WATCH]["on"]["workflow_run"]["workflows"].pop(),
        "watched workflow renamed": lambda w: w["ci.yml"].update(name="Checks"),
        "two at a time": lambda w: w[WATCH].pop("concurrency"),
        "stopped halfway": lambda w: w[WATCH]["concurrency"].update({"cancel-in-progress": True}),
        "pull request takes the turn of main": lambda w: _edit(
            w[WATCH]["concurrency"], r"-\$\{\{ \S+\.event == .*", "", "group"
        ),
        "code of the failed run": lambda w: _watch_job(w)["steps"][0].update(
            {"with": {"ref": "${{ github.event.workflow_run.head_sha }}"}}
        ),
    },
    event_values_stay_out_of_shell_lines: {
        "number of the run": lambda w: _edit(
            _step(w, r"ci_watch\.py"), r'"\$RUN_ID"', "${{ github.event.workflow_run.id }}"
        ),
        "branch of a fork": lambda w: _edit(_step(w, TYPE_CHECK), "$", " ${{ github.head_ref }}"),
        "inside a format": lambda w: _edit(
            _step(w, TYPE_CHECK), "$", " ${{ format('{0}', github.head_ref) }}"
        ),
        "the whole event": lambda w: _edit(_step(w, TYPE_CHECK), "$", " '${{ toJSON(github) }}'"),
    },
    live_model_only_by_hand: {
        "scheduled": lambda w: w["live-e2e.yml"]["on"].update(schedule=[]),
        "secret for the whole job": lambda w: _job(w, LIVE_E2E).update(SECRET_ENV),
        "secret in a second step": lambda w: _job(w, LIVE_E2E)["steps"][0].update(SECRET_ENV),
        "secret on pull requests": lambda w: _step(w, r"run_coverage_gate").update(SECRET_ENV),
    },
    e2e_files_leave_only_after_the_check: {
        "uploaded before the check": lambda w: _job(w, E2E_CHECK)["steps"].reverse(),
        "uploaded after a rejection": lambda w: _smoke_upload(w).update(ALWAYS),
        "unread folder": lambda w: _smoke_upload(w)["with"].update(path="output/e2e-captures/"),
        "unapproved folder": lambda w: _edit(_smoke_upload(w), r" == 'full'", "", "if"),
        "folder left out": lambda w: _edit(
            _smoke_upload(w)["with"], r".*artifact_directory.*", "", "path"
        ),
        "live run leaves nothing": lambda w: _remove(w, LIVE_E2E, UPLOAD),
        "kept forever": lambda w: _smoke_upload(w)["with"].pop("retention-days"),
        "nothing to upload": lambda w: _smoke_upload(w)["with"].update(
            {"if-no-files-found": "warn"}
        ),
    },
    checks_are_never_softened: {
        "one pull request exempt": lambda w: _step(w, TYPE_CHECK).update(ONE_PULL_REQUEST),
        "job allowed to fail": lambda w: _job(w, TYPE_CHECK).update(ONE_PULL_REQUEST),
        "exit code dropped": lambda w: _edit(_step(w, TYPE_CHECK), r"$", " || true; date"),
        "only a warning": lambda w: _edit(_step(w, TYPE_CHECK), r"$", " || echo '::warning::'"),
        "exit code of tee": lambda w: _job(w, TYPE_CHECK)["steps"].append(
            {"run": "uv run pyright | tee pyright.log"}
        ),
    },
    every_job_decides_a_required_check: {
        "job nobody needs": lambda w: w["ci.yml"]["jobs"].update(extra={"steps": []}),
        "required name changed": lambda w: w["ci.yml"]["jobs"]["backend"].update(name="Backend"),
        "not run on main": lambda w: w["ci.yml"]["jobs"]["frontend"].update(PULL_REQUEST_ONLY),
        "same name twice": lambda w: w["ci.yml"]["jobs"].update(w[PR_FORMAT]["jobs"]),
        "skipped when a job fails": lambda w: w["ci.yml"]["jobs"]["backend"].pop("if"),
        "red on a cancelled run": lambda w: w["ci.yml"]["jobs"]["backend"].update(ALWAYS),
        "results not always read": lambda w: _step(w, READS_UNIT).update(MAIN_ONLY),
        "one result not read": lambda w: _edit(_step(w, READS_UNIT), rf"{READS_UNIT}.*", ""),
        "skipped job accepted": lambda w: _edit(_step(w, READS_UNIT), "= success", "!= failure"),
    },
    required_security_checks: {
        "main only": lambda w: w[SECURITY]["on"].pop("pull_request"),
        "dependency review skipped": lambda w: _step(w, LOOKS_UP_DEPENDENCIES).update(MAIN_ONLY),
        "vulnerable dependency ignored": lambda w: _edit(
            _step(w, LOOKS_UP_DEPENDENCIES), r"$", " || true"
        ),
        "dependencies of another change": lambda w: _step(w, LOOKS_UP_DEPENDENCIES)["env"].update(
            HEAD="${{ github.event.pull_request.base.sha }}"
        ),
        "dependencies without history": lambda w: _job(w, LOOKS_UP_DEPENDENCIES)["steps"][0][
            "with"
        ].pop("fetch-depth"),
        "missing language": lambda w: w[SECURITY]["jobs"]["codeql-language"]["strategy"]["matrix"][
            "language"
        ].remove("python"),
        "secret printed": lambda w: _edit(_step(w, LOOKS_FOR_SECRETS), " --redact", ""),
        "first commits only": lambda w: _step(w, LOOKS_FOR_SECRETS)["env"].update(
            HEAD="${{ github.event.pull_request.base.sha }}"
        ),
        "shallow history": lambda w: _job(w, LOOKS_FOR_SECRETS)["steps"][0]["with"].pop(
            "fetch-depth"
        ),
        "secrets ignored": lambda w: _edit(_step(w, LOOKS_FOR_SECRETS), r"\s*$", " || true"),
        "missing CodeQL": lambda w: _remove(w, r"codeql-action/init@", r"codeql-action/analyze@"),
        "CodeQL results not read": lambda w: _remove(w, READS_CODEQL, READS_CODEQL),
        "CodeQL results read on main only": lambda w: _step(w, READS_CODEQL).update(MAIN_ONLY),
        "CodeQL results ignored": lambda w: _edit(_step(w, READS_CODEQL), r"$", " || true"),
        "unpinned secret hygiene": lambda w: _edit(
            _step(w, LOOKS_FOR_SECRETS), r"@sha256:\w+", ":latest"
        ),
    },
    edited_descriptions_are_checked_again: {
        "description edited later": lambda w: _pull_request_types(w).remove("edited"),
        "commit pushed later": lambda w: _pull_request_types(w).remove("synchronize"),
    },
    every_commit_on_main_is_tested: {
        "waiting run replaced": lambda w: w["ci.yml"]["concurrency"].update(
            group="ci-${{ github.ref }}"
        ),
        "pull request runs pile up": lambda w: w["ci.yml"]["concurrency"].update(
            group="ci-${{ github.sha }}"
        ),
        "running commit cancelled": lambda w: w["ci.yml"]["concurrency"].update(
            {"cancel-in-progress": True}
        ),
    },
    retried_tests_count_as_failures: {
        "Playwright": lambda w: _edit(_step(w, SCRIPTED_E2E), SCRIPTED_E2E, r"\g<0> --retries=1"),
        "pytest": lambda w: _edit(_step(w, UNIT_TESTS), UNIT_TESTS, r"\g<0> --reruns 2"),
        "second run": lambda w: _edit(_step(w, UNIT_TESTS), rf"{UNIT_TESTS}.*", r"\g<0> || \g<0>"),
        "second run of a script": lambda w: _edit(
            _step(w, RESEARCH_E2E), r"bash \S+", r"\g<0> || \g<0>"
        ),
        "action": lambda w: _step(w, UNIT_TESTS).update(uses="nick-fields/retry@v3"),
    },
    every_job_has_a_time_limit: {
        "missing": lambda w: _job(w, TYPE_CHECK).pop("timeout-minutes"),
        "nightly run that hangs": lambda w: _nightly_step(w).pop("timeout-minutes"),
        "too close to the job": lambda w: _nightly_step(w).update({"timeout-minutes": 45}),
        "stopped before Playwright": lambda w: _nightly_step(w).update({"timeout-minutes": 35}),
        "research lane that hangs": lambda w: _step(w, RESEARCH_E2E).pop("timeout-minutes"),
        "pull request stopped first": lambda w: _job(w, SCRIPTED_E2E).update(
            {"timeout-minutes": 30}
        ),
        "slow tests that hang": lambda w: _step(w, SLOWED_UNIT_TESTS).pop("timeout-minutes"),
        "shuffled tests that hang": lambda w: _step(w, SHUFFLED_VITEST).pop("timeout-minutes"),
    },
    ci_runs_each_gate_once: {
        "commented out": lambda w: _edit(_step(w, r"gate\.py frontend"), r"(?m)^", "# "),
        "conditional": lambda w: _step(w, r"combine_backend_coverage").update(MAIN_ONLY),
        "twice": lambda w: _job(w, TYPE_CHECK)["steps"].append(_step(w, r"gate\.py frontend")),
        "scheduled": lambda w: w["ci.yml"]["on"].update(schedule=[]),
        "new tests not repeated": lambda w: _remove(w, r"repeat_new", r"repeat_new"),
        "whole E2E suite on a pull request": lambda w: _edit(
            _step(w, SCRIPTED_E2E), r"\S+flows\S+", ""
        ),
    },
    fast_checks_all_report: {
        "hidden by an earlier failure": lambda w: _step(w, r"lint:i18n").pop("if"),
        "step without the name of its check": lambda w: _step(w, r"lint:i18n").update(id="text"),
        "fixes not shown": lambda w: _remove(w, r"lint:i18n", SHOWS_FIXES),
        "fixes only after success": lambda w: _step(w, SHOWS_FIXES).pop("if"),
    },
    lanes_are_prepared_first: {
        "shallow checkout": lambda w: _remove(w, POSTGRES_LANE, FULL_HISTORY),
        "other Node version": lambda w: _remove(w, SCRIPTED_E2E, PINNED_NODE),
        "no packages": lambda w: _remove(w, r"gate\.py backend", r"bun install"),
        "no browser": lambda w: _remove(w, SCRIPTED_E2E, r"playwright install"),
        "no skill inspector": lambda w: _remove(w, RESEARCH_E2E, r"prepare-ci\.sh"),
        "unchecked skips": lambda w: _edit(_step(w, r"lint:e2e-skips"), "lint:e2e-skips", "lint"),
    },
    shard_results_are_merged: {
        "stops at one failure": lambda w: _job(w, POSTGRES_LANE)["strategy"].pop("fail-fast"),
        "not combined": lambda w: _remove(w, READS_UNIT, r"^actions/download-artifact@"),
        "frontend not combined": lambda w: _remove(
            w, r"combine_frontend_coverage", r"^actions/download-artifact@"
        ),
    },
    every_postgres_shard_runs: {
        "one shard less": lambda w: _job(w, POSTGRES_LANE)["strategy"]["matrix"]["shard"].pop(),
    },
    the_report_counts_a_failed_shard_once: {
        "new collecting job": lambda w: w["ci.yml"]["jobs"].update(
            extra={"needs": "backend-unit", "steps": []}
        ),
    },
    failed_lanes_leave_evidence: {
        "PostgreSQL cleanup": lambda w: _step(w, r"cleanup\.py --discover").pop("if"),
        "PostgreSQL receipt": lambda w: _edit(
            _step(w, r"cleanup\.py (?!--)"), "!= 'skipped'", "== 'success'", "if"
        ),
        "E2E files": lambda w: _edit(_smoke_upload(w), r"(always|!cancelled)\(\)", "true", "if"),
        "E2E that never started": lambda w: _remove(w, SCRIPTED_E2E, UPLOAD),
    },
    nightly_covers_every_target: {
        "not after a merge": lambda w: w[NIGHTLY]["on"].pop("push"),
        "after every push": lambda w: w[NIGHTLY]["on"].update(push=None),
        "on pull requests": lambda w: w[NIGHTLY]["on"].update(pull_request=None),
        "main waits for a run by hand": lambda w: _edit(
            w[NIGHTLY]["concurrency"], r"-\$\{\{ github\.event_name \}\}", "", "group"
        ),
        "stopped by the next merge": lambda w: w[NIGHTLY]["concurrency"].update(
            {"cancel-in-progress": True}
        ),
        "whole suite once a day": lambda w: _nightly_job(w, SCRIPTED_E2E).update(
            {"if": ONCE_A_DAY}
        ),
        "merge finds its own run": lambda w: _nightly_job(w, r"event=push").pop("if"),
        "one shard less": lambda w: _merge_rows(w).pop(0),
        "same shard twice": lambda w: _merge_rows(w)[0].update(shard="2/4"),
        "independent jobs left out": lambda w: _drop_row(w, "e2e/independent-chat-jobs.spec.ts"),
        "gateway model checks left out": lambda w: _drop_row(
            w, "e2e/gateway-models-routes.spec.ts"
        ),
        "account mail left out": lambda w: _drop_row(w, "e2e/account-mail.spec.ts"),
        "research search left out": lambda w: _remove(w, RESEARCH_E2E, RESEARCH_E2E),
        "research search once a day": lambda w: _job(w, RESEARCH_E2E).update({"if": ONCE_A_DAY}),
        "row without specs": lambda w: [row.pop("specs", None) for row in _nightly_rows(w)],
        "new company checks left out": lambda w: [
            row["specs"].remove("e2e/gateway-controls-new-company.spec.ts")
            for row in _nightly_rows(w)
            if "e2e/gateway-controls-new-company.spec.ts" in row.get("specs", [])
        ],
        "WebKit removed": lambda w: [
            row.update(project="scripted-full") for row in _nightly_rows(w)
        ],
        "shards ignored": lambda w: _edit(
            _nightly_step(w), r"e2e-shard\.mjs .*", "e2e-shard.mjs 1/4"
        ),
        "switches ignored": lambda w: _nightly_step(w).pop("env"),
        "only some rows": lambda w: _nightly_step(w).update({"if": "matrix.name != 'a'"}),
    },
    listed_specs_exist: {
        "renamed on pull requests": lambda w: _edit(
            _step(w, SCRIPTED_E2E), r"e2e/share-link\.spec\.ts", "e2e/shared-link.spec.ts"
        ),
        "renamed after a merge": lambda w: _merge_rows(w)[-1].update(specs=["e2e/mail.spec.ts"]),
    },
    e2e_shards_are_compared: {
        "not compared": lambda w: _remove(w, SHARD_CHECK, SHARD_CHECK),
        "compared only after success": lambda w: _job(w, SHARD_CHECK).pop("if"),
        "one job not awaited": lambda w: _job(w, SHARD_CHECK).update(needs="suite"),
        "research search not awaited": lambda w: _job(w, SHARD_CHECK).update(
            needs=["suite", "daily"]
        ),
        "one result not read": lambda w: _edit(
            _step(w, r"needs\.daily\.result"), r".*needs\.daily\.result.*", ""
        ),
        "results read only on main": lambda w: _step(w, r"needs\.daily\.result").update(MAIN_ONLY),
        "stopped job accepted": lambda w: _edit(
            _step(w, r"needs\.daily\.result"), r"success\|skipped", "success|skipped|cancelled"
        ),
    },
    nightly_tests_run_slowed_and_shuffled: {
        "on pull requests": lambda w: w[SLOW_TESTS]["on"].update(pull_request=None),
        "missing detector baseline": lambda w: w[SLOW_TESTS]["jobs"].pop("guardrail-regression"),
        "ignored detection loss": lambda w: _step(w, "test_pinned_input_detection_count").update(
            {"continue-on-error": True}
        ),
        "no pauses": lambda w: [row.update(slow="delays") for row in _slowed_rows(w)],
        "one folder less": lambda w: [
            row.update(tests=row["tests"].replace("tests/rooms", "")) for row in _slowed_rows(w)
        ],
        "only some rows": lambda w: _step(w, SLOWED_UNIT_TESTS).update({"if": "matrix.a"}),
        "full speed": lambda w: _edit(_step(w, SLOWED_UNIT_TESTS), r"-p tests\.slow_mode", ""),
        "same order every night": lambda w: _edit(
            _step(w, SHUFFLED_VITEST), r"--sequence\.shuffle\.files", ""
        ),
    },
}


def _problems(workflows: Workflows) -> list[str]:
    return [problem for rule in DEFECTS for problem in rule(workflows)]


def test_workflows_keep_every_rule() -> None:
    assert _problems(_load_workflows()) == []


@pytest.mark.parametrize(
    ("rule", "put_back"),
    [
        pytest.param(rule, put_back, id=f"{rule.__name__}: {defect}")
        for rule, defects in DEFECTS.items()
        for defect, put_back in defects.items()
    ],
)
def test_rule_notices_its_defect(rule: Rule, put_back: Callable[[Workflows], object]) -> None:
    workflows = _load_workflows()
    put_back(workflows)
    assert rule(workflows), "The rule misses this defect, or the entry no longer breaks anything"


def test_exception_that_is_no_longer_true_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    exceptions = OUTSIDE_REQUIRED_CHECKS | {"office"}
    monkeypatch.setitem(globals(), "OUTSIDE_REQUIRED_CHECKS", exceptions)
    assert every_job_decides_a_required_check(_load_workflows()) == [
        "office now decides a required check: remove it from OUTSIDE_REQUIRED_CHECKS"
    ]


def test_rules_accept_harmless_edits() -> None:
    workflows = _load_workflows()
    for _, job in _jobs(workflows):
        job["timeout-minutes"] += 5
        job["steps"].insert(0, {"run": "echo added"})
        for number, step in enumerate(job["steps"]):
            step["name"] = f"Renamed {number}"
    _step(workflows, RUN_ONCE_IN_CI[0]).update({"if": "${{ !cancelled() }}"})
    _job(workflows, r"gate\.py backend")["strategy"]["matrix"]["shard"].append("added")
    assert _problems(workflows) == []


def test_test_runners_are_not_set_to_retry() -> None:
    settings = (
        "backend/pyproject.toml",
        "frontend/package.json",
        "frontend/vitest.config.ts",
        "frontend/playwright.config.mts",
        "frontend/scripts/e2e-lane-runtime.mjs",
    )
    specs = (REPO_ROOT / "frontend/e2e").rglob("*.spec.ts")
    files = [*(REPO_ROOT / name for name in settings), *specs]
    assert [str(path) for path in files if RETRY.search(path.read_text(encoding="utf-8"))] == []
    assert RETRY.search("retries: process.env.CI ? 2 : 0")
    script = (REPO_ROOT / "scripts/run-research-search-e2e.sh").read_text(encoding="utf-8")
    _, config, run = script.partition("module.exports")
    assert config and not RETRY.search(run)
