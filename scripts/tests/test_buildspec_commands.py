"""The command dispatch of scripts/buildspec.yml (spec 002, I5.1): each allowed command runs its script from the
verified copy, the old release path is refused naming Argo CD, anything else is refused naming the command."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import needs_bash
from test_templates_m3_deploy import Sandbox, dispatch_script, verify_script

STATUS_ENV = {"ARGOCD_APP": "platform", "ARGOCD_REVISION": "a" * 40, "ARGOCD_TIMEOUT": "900"}


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


@needs_bash
@pytest.mark.parametrize(
    ("command", "script", "arguments", "extra"),
    [
        ("addons", "scripts/helm_addons.sh", "", {}),
        ("register", "scripts/argocd_register.sh", "", {}),
        ("status", "scripts/argocd_status.sh", f"--app platform --revision {'a' * 40} --timeout 900", STATUS_ENV),
        ("unregister", "scripts/argocd_unregister.sh", "--step root", {"UNREGISTER_STEP": "root"}),
    ],
)
def test_each_allowed_command_runs_its_script_from_the_verified_copy(
    sandbox: Sandbox, command: str, script: str, arguments: str, extra: dict[str, str]
) -> None:
    sandbox.verified.mkdir()
    target = sandbox.verified / script
    target.parent.mkdir(parents=True)
    target.write_text('echo "ran ${0} in $(basename "$PWD") with [$*] $(basename "$KUBECONFIG")"\n', encoding="utf-8")
    result = sandbox.run(dispatch_script(), DEPLOY_COMMAND=command, **extra)
    assert result.returncode == 0, result.stderr
    assert f"ran {script} in verified with [{arguments}]" in result.stdout
    assert any(call.startswith("eks update-kubeconfig --name eksc-test") for call in sandbox.aws_calls())


@needs_bash
@pytest.mark.parametrize("command", ["deploy", "uninstall"])
def test_the_old_release_path_is_refused_naming_argo_cd(sandbox: Sandbox, command: str) -> None:
    digest = sandbox.archive({"scripts/helm_addons.sh": "echo ok\n"})
    install = sandbox.run(verify_script(), DEPLOY_COMMAND=command, SOURCE_SHA256=digest)
    assert install.returncode != 0 and "Argo CD" in install.stderr and command in install.stderr
    assert sandbox.aws_calls() == []  # refused before any download
    sandbox.verified.mkdir()
    build = sandbox.run(dispatch_script(), DEPLOY_COMMAND=command)
    assert build.returncode != 0 and "Argo CD" in build.stderr
    assert sandbox.aws_calls() == []


@needs_bash
@pytest.mark.parametrize("command", ["shell", "addons; id", "ADDONS"])
def test_an_unknown_command_is_refused_naming_it(sandbox: Sandbox, command: str) -> None:
    digest = sandbox.archive({"scripts/helm_addons.sh": "echo ok\n"})
    install = sandbox.run(verify_script(), DEPLOY_COMMAND=command, SOURCE_SHA256=digest)
    assert install.returncode != 0 and f"DEPLOY_COMMAND {command} is not allowed" in install.stderr
    sandbox.verified.mkdir()
    build = sandbox.run(dispatch_script(), DEPLOY_COMMAND=command)
    assert build.returncode != 0 and f"DEPLOY_COMMAND {command} is not allowed" in build.stderr
    assert sandbox.aws_calls() == []


@needs_bash
def test_a_script_missing_from_the_archive_fails(sandbox: Sandbox) -> None:
    sandbox.verified.mkdir()
    result = sandbox.run(dispatch_script(), DEPLOY_COMMAND="unregister", UNREGISTER_STEP="root")
    assert result.returncode != 0 and "not part of the verified source archive" in result.stderr


@needs_bash
@pytest.mark.parametrize("missing", ["ARGOCD_APP", "ARGOCD_REVISION", "ARGOCD_TIMEOUT"])
def test_status_needs_its_three_values(sandbox: Sandbox, missing: str) -> None:
    sandbox.verified.mkdir()
    (sandbox.verified / "scripts").mkdir()
    (sandbox.verified / "scripts" / "argocd_status.sh").write_text("echo ran\n", encoding="utf-8")
    env = {k: v for k, v in STATUS_ENV.items() if k != missing}
    result = sandbox.run(dispatch_script(), DEPLOY_COMMAND="status", **env)
    assert result.returncode != 0 and missing in result.stderr
    assert sandbox.aws_calls() == []


def test_the_buildspec_marks_the_administrator_access_as_kept_until_spec_003() -> None:
    from test_templates_m3_deploy import BUILDSPEC

    text = BUILDSPEC.read_text(encoding="utf-8")
    assert "spec 003" in text and "administrator access" in text
