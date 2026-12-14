"""Tests of scripts/argocd_status.sh (task I4.3) with fake aws and kubectl executables: nothing touches a cluster."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from conftest import BASH, REPO, needs_bash

SCRIPT = REPO / "scripts" / "argocd_status.sh"
COMMIT = "c" * 40
ACCOUNT = "123456789012"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/example"

FAKE_AWS = r"""#!/usr/bin/env bash
echo "aws $*" >> "$CALL_LOG"
if [ "$1" = "elbv2" ]; then echo "${FAKE_ZONE-ZEXAMPLE12345}"; exit 0; fi
exit 0
"""

# The Argo CD fields are told apart by the JSONPath the script asks for; the root and the application by their name.
FAKE_KUBECTL = r"""#!/usr/bin/env bash
echo "kubectl $*" >> "$CALL_LOG"
args="$*"
case "$args" in
  *"annotate application"*) exit 0 ;;
  *"get ingress"*) printf '%s' "${FAKE_ALB:-}"; exit 0 ;;
  *"logs job/"*) echo "migration log: relation missing ${FAKE_LOG_NOISE:-}"; exit 0 ;;
  *"get events"*) echo "5m Warning FailedScheduling pod/x ${FAKE_EVENT_NOISE:-}"; exit 0 ;;
esac
case "$args" in
  *"get application root-eks-"*) prefix="FAKE_ROOT" ;;
  *"get application"*) prefix="FAKE_APP" ;;
  *) exit 0 ;;
esac
case "$args" in
  *"range .status.conditions"*) var="${prefix}_CONDITIONS" ;;
  *"range .status.resources"*) var="${prefix}_RESOURCES" ;;
  *"range .status.operationState.syncResult"*) var="${prefix}_HOOKS" ;;
  *"status.operationState.finishedAt"*) var="${prefix}_FINISHED" ;;
  *"status.operationState.phase"*) var="${prefix}_PHASE" ;;
  *"status.operationState.message"*) var="${prefix}_MESSAGE" ;;
  *"status.sync.revisions"*) var="${prefix}_REVS" ;;
  *"status.sync.revision}"*) var="${prefix}_REV" ;;
  *"spec.sources"*) var="${prefix}_TARGETS" ;;
  *"status.sync.status"*) var="${prefix}_SYNC" ;;
  *"status.health.status"*) var="${prefix}_HEALTH" ;;
  *) exit 0 ;;
esac
printf '%s' "${!var:-}"
"""

BASE_ENV = {
    "ENV_TYPE": "dev",
    "CONTEXT": "oecalc",
    "AWS_REGION": "us-east-2",
    "TAG_TEAM_OWNER": "nube-segura",
    "TAG_PROJECT_NAME": "over-engineered-calculator",
    "TAG_APP_NAME": "calc-api",
    "TAG_REPO_NAME": "example-repo",
    "POLL_SECONDS": "0",
    "ADDRESS_POLL_SECONDS": "0",
    "ADDRESS_TIMEOUT_SECONDS": "0",
    "FAKE_ROOT_REVS": f"{'a' * 40} {COMMIT}",
    "FAKE_ROOT_SYNC": "Synced",
    "FAKE_APP_SYNC": "Synced",
    "FAKE_APP_HEALTH": "Healthy",
    "FAKE_APP_REVS": f"{'1' * 40} {'1' * 40}",
    "FAKE_APP_TARGETS": f"{'1' * 40} {'1' * 40}",
    "FAKE_ALB": "alb.example.invalid",
}


class Run:
    def __init__(self, result: subprocess.CompletedProcess[str], log: Path) -> None:
        self.result = result
        self.calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        self.output = result.stdout + result.stderr

    @property
    def ok(self) -> bool:
        return self.result.returncode == 0

    def has(self, prefix: str) -> bool:
        return any(call.startswith(prefix) for call in self.calls)


@pytest.fixture
def run_script(tmp_path: Path) -> Any:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("aws", FAKE_AWS), ("kubectl", FAKE_KUBECTL)):
        (bin_dir / name).write_text(text, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "calls.log"

    def run(*arguments: str, **overrides: str | None) -> Run:
        assert BASH is not None
        log.unlink(missing_ok=True)
        env = {**os.environ, **BASE_ENV, "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}"}
        env["CALL_LOG"] = log.as_posix()
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        args = arguments or ("--app", "calculator", "--revision", COMMIT, "--timeout", "0")
        result = subprocess.run(
            [BASH, SCRIPT.relative_to(REPO).as_posix(), *args],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return Run(result, log)

    return run


@needs_bash
def test_a_healthy_calculator_publishes_both_parameters_with_the_five_tags(run_script: Any) -> None:
    run = run_script()
    assert run.ok, run.output
    for leaf in ("dns-name", "hosted-zone-id"):
        assert run.has(f"aws ssm put-parameter --name /oecalc/dev/api-backends/eks/{leaf} ")
    tag_calls = [call for call in run.calls if call.startswith("aws ssm add-tags-to-resource")]
    assert len(tag_calls) == 2
    for call in tag_calls:
        for key in ("team-owner", "project-name", "app-name", "repo-name", "env-type"):
            assert f"Key={key},Value=" in call
        assert "Key=env-type,Value=dev" in call
    assert "alb.example.invalid" not in run.output
    assert "shared-resources" in run.output


@needs_bash
def test_the_root_is_refreshed_before_the_application(run_script: Any) -> None:
    run = run_script()
    refreshes = [call for call in run.calls if "annotate application" in call]
    assert "root-eks-dev" in refreshes[0] and "calculator" in refreshes[1]


@needs_bash
def test_a_healthy_platform_registers_nothing(run_script: Any) -> None:
    run = run_script("--app", "platform", "--revision", COMMIT, "--timeout", "0")
    assert run.ok, run.output
    assert not run.has("aws ")
    assert "platform is Synced and Healthy" in run.output


@needs_bash
def test_a_timeout_prints_state_health_and_events_redacted_and_fails(run_script: Any) -> None:
    run = run_script(
        FAKE_APP_HEALTH="Progressing",
        FAKE_APP_RESOURCES=f"Deployment/add Progressing\nDeployment/history Healthy {ACCOUNT}\n",
        FAKE_APP_MESSAGE=f"waiting for {ROLE_ARN}",
        FAKE_EVENT_NOISE=ROLE_ARN,
    )
    assert not run.ok
    assert ACCOUNT not in run.output
    assert "not Synced and Healthy" in run.output
    assert "sync Synced, health Progressing" in run.output
    assert "Deployment/add Progressing" in run.output
    assert "FailedScheduling" in run.output
    assert "arn:aws:iam::<account>:role/<name>" in run.output
    assert not run.has("aws ")


@needs_bash
def test_a_degraded_rollout_is_reported_as_degraded(run_script: Any) -> None:
    run = run_script(FAKE_APP_HEALTH="Degraded", FAKE_APP_RESOURCES="Deployment/add Degraded\n")
    assert not run.ok
    assert "health Degraded" in run.output


@needs_bash
def test_a_root_that_has_not_reached_the_commit_times_out(run_script: Any) -> None:
    run = run_script(FAKE_ROOT_REVS="b" * 40)
    assert not run.ok
    assert "did not report the expected configuration commit" in run.output
    assert not run.has("aws ")


@needs_bash
def test_an_application_at_another_revision_than_its_spec_is_not_ready(run_script: Any) -> None:
    run = run_script(FAKE_APP_REVS=f"{'2' * 40} {'1' * 40}")
    assert not run.ok
    assert not run.has("aws ")


@needs_bash
def test_a_repository_error_is_printed(run_script: Any) -> None:
    url = f"https://codeconnections.us-east-2.amazonaws.com/git-http/{ACCOUNT}/us-east-2/abc/owner/repo.git"
    run = run_script(
        FAKE_APP_SYNC="Unknown",
        FAKE_APP_CONDITIONS=f"ComparisonError: failed to read repository {url}: authentication required\n",
    )
    assert not run.ok
    assert "ComparisonError: failed to read repository" in run.output
    assert "<repository-url>" in run.output
    assert ACCOUNT not in run.output


@needs_bash
def test_a_failed_hook_prints_the_job_log_and_stops_early(run_script: Any) -> None:
    run = run_script(
        FAKE_APP_HEALTH="Progressing",
        FAKE_APP_PHASE="Failed",
        FAKE_APP_FINISHED="2999-01-01T00:00:00Z",
        FAKE_APP_MESSAGE="one or more synchronization tasks completed unsuccessfully",
        FAKE_APP_HOOKS="Job migrate-1 Failed\nServiceAccount migrate Succeeded\n",
        FAKE_LOG_NOISE=ROLE_ARN,
    )
    assert not run.ok
    assert "sync operation of calculator failed" in run.output
    assert "Log of the failed hook Job migrate-1" in run.output
    assert "migration log: relation missing" in run.output
    assert run.has("kubectl --namespace calculator logs job/migrate-1")
    assert ACCOUNT not in run.output


@needs_bash
@pytest.mark.parametrize("name", ["APP", "ROOT"])
def test_a_stale_failed_operation_is_not_terminal(run_script: Any, name: str) -> None:
    stale = {f"FAKE_{name}_PHASE": "Failed", f"FAKE_{name}_FINISHED": "2000-01-01T00:00:00Z"}
    overrides = {**stale, "FAKE_APP_HEALTH": "Progressing"} if name == "APP" else {**stale, "FAKE_ROOT_REVS": "b" * 40}
    run = run_script(**overrides)
    assert not run.ok
    assert "sync operation of" not in run.output and "the sync of" not in run.output
    assert "seconds" in run.output


@needs_bash
def test_a_failed_root_operation_of_this_wait_is_terminal(run_script: Any) -> None:
    run = run_script(FAKE_ROOT_PHASE="Failed", FAKE_ROOT_FINISHED="2999-01-01T00:00:00Z", FAKE_ROOT_REVS="b" * 40)
    assert not run.ok
    assert "the sync of root-eks-dev failed" in run.output


@needs_bash
def test_a_stale_failure_followed_by_a_healthy_state_passes(run_script: Any) -> None:
    run = run_script(FAKE_APP_PHASE="Failed", FAKE_APP_FINISHED="2000-01-01T00:00:00Z")
    assert run.ok, run.output


@needs_bash
def test_a_root_at_a_different_commit_says_so_on_timeout(run_script: Any) -> None:
    other = "b" * 40
    run = run_script(FAKE_ROOT_REVS=f"{'a' * 40} {other}")
    assert not run.ok
    assert "reports a different one" in run.output
    assert other in run.output


@needs_bash
def test_an_ingress_address_with_odd_characters_is_refused_before_the_query(run_script: Any) -> None:
    run = run_script(FAKE_ALB="x'] | [0]")
    assert not run.ok
    assert "unexpected format" in run.output
    assert not run.has("aws ")


@needs_bash
def test_no_address_after_the_limit_registers_nothing(run_script: Any) -> None:
    run = run_script(FAKE_ALB="")
    assert not run.ok
    assert "nothing was registered" in run.output
    assert not run.has("aws ")


@needs_bash
def test_an_unexpected_zone_id_registers_nothing(run_script: Any) -> None:
    run = run_script(FAKE_ZONE="None")
    assert not run.ok
    assert not run.has("aws ssm")


@needs_bash
@pytest.mark.parametrize(
    "arguments",
    [
        ("--app", "other", "--revision", COMMIT, "--timeout", "10"),
        ("--app", "calculator", "--revision", "abc", "--timeout", "10"),
        ("--app", "calculator", "--revision", COMMIT, "--timeout", "ten"),
        ("--app", "calculator", "--revision", COMMIT),
        ("--bogus",),
    ],
)
def test_bad_arguments_are_refused_before_any_call(run_script: Any, arguments: tuple[str, ...]) -> None:
    run = run_script(*arguments)
    assert not run.ok
    assert run.calls == []


@needs_bash
def test_a_missing_environment_variable_is_named(run_script: Any) -> None:
    run = run_script(CONTEXT=None)
    assert not run.ok
    assert "CONTEXT" in run.output


def test_the_script_has_no_set_x_and_never_echoes_an_aws_value() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"set\s+-[a-z]*x", text)
    for line in text.splitlines():
        if re.search(r"\b(echo|printf|cat|tee)\b|<<", line):
            assert not re.search(r"\$\{?(alb_address|zone_id|value|2)\b", line), line
