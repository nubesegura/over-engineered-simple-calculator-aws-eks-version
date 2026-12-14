"""Tests of scripts/run_deploy_build.py: the source archive and the CodeBuild run (faked command lines)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import run_deploy_build as rdb
from cfn_deploy import DeployError
from conftest import FakeCli, Reply

SHA = "[0-9a-f]{64}"


@pytest.fixture
def archive_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(rdb, "OUTPUT_DIR", tmp_path / "out")
    return tmp_path


def test_archive_holds_scripts_addons_and_gitops_without_tests_or_caches(archive_dir: Path) -> None:
    path, digest = rdb.build_archive()
    names = zipfile.ZipFile(path).namelist()
    assert "scripts/helm_addons.sh" in names and "scripts/buildspec.yml" in names
    assert "scripts/argocd_register.sh" in names and any(n.startswith("gitops/") for n in names)
    assert any(n.startswith("chart-addons/") for n in names)
    assert not any("/tests/" in n or "__pycache__" in n or n.endswith(".pyc") for n in names)
    assert names == sorted(names)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()


def test_archive_is_deterministic(archive_dir: Path) -> None:
    first = rdb.build_archive(target=archive_dir / "a.zip")[1]
    second = rdb.build_archive(target=archive_dir / "b.zip")[1]
    assert first == second


def test_archive_needs_the_addons_script(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "x.sh").write_text("true\n", encoding="utf-8")
    with pytest.raises(DeployError):
        rdb.build_archive(tmp_path, tmp_path / "o.zip")


def fake_world(cli: FakeCli, status: str) -> None:
    cli.on(
        "cloudformation describe-stacks",
        lambda c: {
            "Stacks": [
                {
                    "StackStatus": "CREATE_COMPLETE",
                    "Outputs": [
                        {
                            "OutputKey": "SourceBucket",
                            "OutputValue": "aws-sam-cli-managed-default-samclisourcebucket-abc",
                        },
                        {"OutputKey": "ProjectName", "OutputValue": "cbp-useast2-oecalc-eks-deploy-dev"},
                    ],
                }
            ]
        },
    )
    cli.on("s3 cp", Reply())
    cli.on("codebuild start-build", {"build": {"id": "cbp-useast2-oecalc-eks-deploy-dev:1"}})
    cli.on(
        "codebuild batch-get-builds",
        {"builds": [{"buildStatus": status, "logs": {"groupName": "g", "streamName": "s"}}]},
    )
    cli.on("logs get-log-events", {"events": [{"message": "arn:aws:iam::123456789012:role/x\n"}, {"message": "done"}]})


def test_run_uploads_starts_and_reports(
    archive_dir: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = archive_dir / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    fake_world(cli, "SUCCEEDED")
    assert rdb.main(["run", "--env", "dev", "--command", "addons"]) == 0
    upload = cli.called("s3 cp")[0]
    assert upload[-1].startswith(
        "s3://aws-sam-cli-managed-default-samclisourcebucket-abc/over-engineered-simple-calculator-aws-eks-version/dev/"
    )
    start = cli.called("codebuild start-build")[0]
    overrides: list[dict[str, Any]] = json.loads(start[start.index("--environment-variables-override") + 1])
    values = {o["name"]: o["value"] for o in overrides}
    assert values["DEPLOY_COMMAND"] == "addons"
    assert values["SOURCE_SHA256"] in upload[-1]
    assert start[start.index("--source-type-override") + 1] == "S3"
    out = capsys.readouterr().out + summary.read_text(encoding="utf-8")
    assert "123456789012" not in out and "done" in out and "SUCCEEDED" in out


@pytest.mark.parametrize("status", ["FAILED", "FAULT", "STOPPED", "TIMED_OUT"])
def test_run_fails_when_the_build_does_not_succeed(archive_dir: Path, cli: FakeCli, status: str) -> None:
    fake_world(cli, status)
    assert rdb.main(["run", "--env", "dev", "--command", "addons"]) == 1


def start_values(cli: FakeCli) -> dict[str, str]:
    start = cli.called("codebuild start-build")[0]
    return {o["name"]: o["value"] for o in json.loads(start[start.index("--environment-variables-override") + 1])}


# --------------------------------------------------------------------------- allowed commands (14.2, 14.3)
COMMIT = "0123456789abcdef0123456789abcdef01234567"
REGISTER_ENV = {
    "GITHUB_ORGANIZATION": "example-org",
    "CONFIG_REPOSITORY_NAME": "example-gitops",
    "CONNECTION_PARAMETER": "/baseline/codeconnections/github-connection-arn",
    "WAF_ACL_PARAMETER": "",
    "WEB_ORIGIN": "https://page.example.invalid",
    "COGNITO_USER_POOL_ID": "us-east-2_ExamplePool",
    "COGNITO_APP_CLIENT_ID": "exampleclientid123",
    "AWS_REGION": "us-east-2",
}
REGISTER_NAMES = list(REGISTER_ENV)


@pytest.mark.parametrize("command", ["deploy", "uninstall"])
def test_the_old_release_path_is_refused_naming_argo_cd(
    command: str, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rdb.main(["run", "--env", "dev", "--command", command]) == 1
    out = capsys.readouterr().out
    assert "Argo CD" in out and command in out
    assert not cli.calls


def test_an_unknown_command_is_refused_naming_it(cli: FakeCli, capsys: pytest.CaptureFixture[str]) -> None:
    assert rdb.main(["run", "--env", "dev", "--command", "rm -rf"]) == 1
    assert "rm -rf" in capsys.readouterr().out and not cli.calls


def test_passthrough_names_outside_the_allow_list_are_refused() -> None:
    assert "SOURCE_SHA256" not in rdb.PASSTHROUGH_ALLOWED and "DEPLOY_COMMAND" not in rdb.PASSTHROUGH_ALLOWED
    assert "SOURCE_COMMIT" not in rdb.PASSTHROUGH_ALLOWED  # taken from the archived commit, never passed
    with pytest.raises(DeployError, match="not allowed"):
        rdb.build_overrides("register", [*REGISTER_NAMES, "IMAGE_DIGEST"], "dev", {**REGISTER_ENV, "IMAGE_DIGEST": "x"})
    with pytest.raises(DeployError, match="not allowed"):
        rdb.build_overrides("addons", ["WEB_ORIGIN"], "dev", REGISTER_ENV)
    with pytest.raises(SystemExit):
        rdb.main(["run", "--env", "dev", "--command", "register", "--pass", "DEPLOY_COMMAND"])


def test_register_overrides_leave_an_empty_optional_value_out() -> None:
    overrides = rdb.build_overrides("register", REGISTER_NAMES, "dev", REGISTER_ENV)
    assert {o["name"] for o in overrides} == set(REGISTER_NAMES) - {"WAF_ACL_PARAMETER"}


@pytest.mark.parametrize("name", rdb.REGISTER_REQUIRED)
def test_an_empty_or_missing_required_value_fails_without_printing_it(name: str) -> None:
    with pytest.raises(DeployError, match=f"{name} is empty"):
        rdb.build_overrides("register", REGISTER_NAMES, "dev", {**REGISTER_ENV, name: "  "})
    with pytest.raises(DeployError, match=f"needs {name}"):
        rdb.build_overrides("register", [n for n in REGISTER_NAMES if n != name], "dev", REGISTER_ENV)


def test_prod_needs_the_web_acl_parameter_by_name() -> None:
    with pytest.raises(DeployError, match="WAF_ACL_PARAMETER"):
        rdb.build_overrides("register", REGISTER_NAMES, "prod", REGISTER_ENV)
    waf = {**REGISTER_ENV, "WAF_ACL_PARAMETER": "/baseline/waf/web-acl-arn"}
    assert "WAF_ACL_PARAMETER" in {o["name"] for o in rdb.build_overrides("register", REGISTER_NAMES, "prod", waf)}


@pytest.mark.parametrize(
    ("name", "bad"),
    [
        ("GITHUB_ORGANIZATION", "-bad"),
        ("CONFIG_REPOSITORY_NAME", "has space"),
        ("CONNECTION_PARAMETER", "no-leading-slash"),
        ("WAF_ACL_PARAMETER", "/with space"),
        ("WEB_ORIGIN", "http://page.example.invalid"),
        ("WEB_ORIGIN", "https://page.example.invalid/path"),
        ("COGNITO_USER_POOL_ID", "nopool"),
        ("COGNITO_APP_CLIENT_ID", "Bad_Client"),
        ("AWS_REGION", "useast2"),
        ("TAG_TEAM_OWNER", "bad;value"),
    ],
)
def test_formats_are_checked_and_the_value_is_not_echoed(name: str, bad: str) -> None:
    with pytest.raises(DeployError) as error:
        rdb.build_overrides("register", [*REGISTER_NAMES, name], "dev", {**REGISTER_ENV, name: bad})
    assert bad not in str(error.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CONNECTION_PARAMETER", "/baseline/123456789012/connection"),
        ("TAG_TEAM_OWNER", "team 123456789012"),
        ("COGNITO_USER_POOL_ID", "us-east-2_123456789012"),
    ],
)
def test_a_value_that_holds_an_account_id_is_refused(name: str, value: str) -> None:
    with pytest.raises(DeployError, match="twelve-digit") as error:
        rdb.build_overrides("register", [*REGISTER_NAMES, name], "dev", {**REGISTER_ENV, name: value})
    assert "123456789012" not in str(error.value)


def test_status_and_unregister_options_are_checked() -> None:
    good = {"app": "calculator", "revision": COMMIT, "timeout": "900", "step": None}
    assert rdb.option_values("status", good) == {
        "ARGOCD_APP": "calculator",
        "ARGOCD_REVISION": COMMIT,
        "ARGOCD_TIMEOUT": "900",
    }
    assert rdb.option_values("unregister", {"step": "leftovers"}) == {"UNREGISTER_STEP": "leftovers"}
    assert rdb.option_values("addons", {}) == {}
    for key, bad in (
        ("app", "root"),
        ("revision", "abc"),
        ("revision", "A" * 40),
        ("timeout", "0"),
        ("timeout", "abc"),
        ("timeout", str(rdb.STATUS_TIMEOUT_MAX_SECONDS + 1)),
    ):
        with pytest.raises(DeployError):
            rdb.option_values("status", {**good, key: bad})
    with pytest.raises(DeployError, match="--step"):
        rdb.option_values("unregister", {"step": "everything"})
    with pytest.raises(DeployError, match="not accepted"):
        rdb.option_values("addons", {"step": "root"})
    with pytest.raises(DeployError, match="not accepted"):
        rdb.option_values("status", {**good, "step": "root"})


def test_the_status_wait_fits_the_build_budget() -> None:
    address_wait, install_margin, project_limit = 300, 180, 30 * 60
    assert rdb.STATUS_TIMEOUT_MAX_SECONDS + address_wait + install_margin <= project_limit
    assert "TimeoutInMinutes: 30" in (rdb.REPO_ROOT / "templates" / "deploy.yaml").read_text(encoding="utf-8")


def test_a_revision_may_hold_twelve_digits_but_no_override_value_may() -> None:
    commit = "123456789012" + "a" * 28
    revision = rdb.option_values("status", {"app": "platform", "revision": commit, "timeout": "60"})
    assert revision["ARGOCD_REVISION"] == commit  # a commit id is checked by its own format
    with pytest.raises(DeployError, match="twelve-digit"):
        rdb.build_overrides("register", [*REGISTER_NAMES], "dev", {**REGISTER_ENV, "COGNITO_APP_CLIENT_ID": commit})


def test_status_run_passes_names_and_never_logs_values(
    archive_dir: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(archive_dir / "summary.md"))
    fake_world(cli, "SUCCEEDED")
    argv = ["run", "--env", "dev", "--command", "status", "--app", "platform", "--revision", COMMIT, "--timeout", "900"]
    assert rdb.main(argv) == 0
    values = start_values(cli)
    assert values["DEPLOY_COMMAND"] == "status"
    assert (values["ARGOCD_APP"], values["ARGOCD_REVISION"], values["ARGOCD_TIMEOUT"]) == ("platform", COMMIT, "900")


def test_unregister_run_passes_the_step(archive_dir: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(archive_dir / "summary.md"))
    fake_world(cli, "SUCCEEDED")
    assert rdb.main(["run", "--env", "dev", "--command", "unregister", "--step", "root"]) == 0
    assert start_values(cli)["UNREGISTER_STEP"] == "root"


def test_register_run_takes_the_commit_from_the_archive_and_never_logs_values(
    archive_dir: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = archive_dir / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    for name, value in REGISTER_ENV.items():
        monkeypatch.setenv(name, value)
    fake_world(cli, "SUCCEEDED")
    cli.on("git status", Reply(""))
    cli.on("git -C", lambda c: Reply("" if c[3] == "status" else COMMIT + "\n"))
    argv = ["run", "--env", "dev", "--command", "register"]
    for name in REGISTER_NAMES:
        argv += ["--pass", name]
    assert rdb.main(argv) == 0
    values = start_values(cli)
    assert values["SOURCE_COMMIT"] == COMMIT and values["DEPLOY_COMMAND"] == "register"
    assert values["CONNECTION_PARAMETER"] == REGISTER_ENV["CONNECTION_PARAMETER"] and "WAF_ACL_PARAMETER" not in values
    out = capsys.readouterr().out + summary.read_text(encoding="utf-8")
    for private in ("exampleclientid123", "us-east-2_ExamplePool", "page.example.invalid", "123456789012"):
        assert private not in out


def test_register_stops_when_the_archived_folders_differ_from_the_commit(
    archive_dir: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in REGISTER_ENV.items():
        monkeypatch.setenv(name, value)
    fake_world(cli, "SUCCEEDED")
    cli.on("git -C", lambda c: Reply(" M scripts/x.sh\n" if c[3] == "status" else COMMIT))
    argv = ["run", "--env", "dev", "--command", "register"]
    for name in REGISTER_NAMES:
        argv += ["--pass", name]
    assert rdb.main(argv) == 1
    assert not cli.called("s3 cp") and not cli.called("codebuild start-build")


def test_an_empty_required_value_stops_before_anything_is_uploaded(
    archive_dir: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {**REGISTER_ENV, "COGNITO_USER_POOL_ID": ""}.items():
        monkeypatch.setenv(name, value)
    fake_world(cli, "SUCCEEDED")
    argv = ["run", "--env", "dev", "--command", "register"]
    for name in REGISTER_NAMES:
        argv += ["--pass", name]
    assert rdb.main(argv) == 1
    assert not cli.called("s3 cp") and not cli.called("codebuild start-build")


def test_source_archive_includes_gitops_without_its_tests_and_is_deterministic(archive_dir: Path) -> None:
    first_path, first = rdb.build_archive(target=archive_dir / "a.zip")
    names = zipfile.ZipFile(first_path).namelist()
    assert "chart/Chart.yaml" in names and "gitops/root/Chart.yaml" in names
    assert not any(n.startswith(("chart/tests", "gitops/tests")) for n in names)
    assert "scripts/helm_deploy.sh" not in names
    assert rdb.build_archive(target=archive_dir / "b.zip")[1] == first
