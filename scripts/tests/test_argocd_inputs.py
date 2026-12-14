"""Tests of scripts/argocd_inputs.py: each missing input is named, a malformed connection ARN is refused and no value
is ever printed (spec 002, I5.3, requirement 1.4)."""

from __future__ import annotations

from pathlib import Path

import argocd_inputs as inputs
import cfn_deploy
import pytest
from cfn_deploy import DeployError
from conftest import FakeCli, Reply

CONNECTION = "arn:aws:codeconnections:us-east-2:123456789012:connection/12345678-1234-1234-1234-123456789abc"
GOOD = {
    "ARGOCD_IDC_INSTANCE_ARN": "arn:aws:sso:::instance/ssoins-0123456789abcdef",
    "ARGOCD_IDC_REGION": "us-east-2",
    "ARGOCD_ADMIN_IDENTITY_ID": "12345678-90ab-cdef-1234-567890abcdef",
    "GITOPS_APP_ID": "1234567",
    "GITOPS_APP_PRIVATE_KEY_SET": "true",
}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*GOOD, inputs.FALLBACK, "CFN_PARAM_CodeConnectionArn"):
        monkeypatch.delenv(name, raising=False)


def test_complete_inputs_pass() -> None:
    inputs.check("dev", GOOD)
    inputs.check("prod", GOOD)


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("ARGOCD_IDC_INSTANCE_ARN", "Secret 'ARGOCD_IDC_INSTANCE_ARN'"),
        ("ARGOCD_IDC_REGION", "Variable 'ARGOCD_IDC_REGION'"),
        ("ARGOCD_ADMIN_IDENTITY_ID", "Secret 'ARGOCD_ADMIN_IDENTITY_ID'"),
        ("GITOPS_APP_ID", "Variable 'GITOPS_APP_ID'"),
        ("GITOPS_APP_PRIVATE_KEY_SET", "Secret 'GITOPS_APP_PRIVATE_KEY'"),
    ],
)
def test_each_missing_input_is_named(name: str, label: str) -> None:
    environ = {k: v for k, v in GOOD.items() if k != name}
    with pytest.raises(DeployError, match=label):
        inputs.check("dev", environ)
    with pytest.raises(DeployError, match=label):
        inputs.check("dev", {**GOOD, name: "  "})


def test_the_first_missing_input_is_the_one_reported() -> None:
    with pytest.raises(DeployError, match="ARGOCD_IDC_INSTANCE_ARN"):
        inputs.check("dev", {})


@pytest.mark.parametrize(
    ("name", "bad"),
    [
        ("ARGOCD_IDC_INSTANCE_ARN", "arn:aws:sso:::instance/short"),
        ("ARGOCD_IDC_REGION", "useast2"),
        ("ARGOCD_ADMIN_IDENTITY_ID", "not-an-identity"),
        ("GITOPS_APP_ID", "app-one"),
        (inputs.FALLBACK, "arn:aws:codeconnections:us-east-2:123:connection/x"),
    ],
)
def test_a_malformed_value_is_refused_and_not_echoed(name: str, bad: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(DeployError) as error:
        inputs.check("dev", {**GOOD, name: bad})
    assert bad not in str(error.value) and name in str(error.value)
    assert bad not in capsys.readouterr().out


def test_the_key_flag_must_be_exactly_true() -> None:
    with pytest.raises(DeployError, match="GITOPS_APP_PRIVATE_KEY"):
        inputs.check("dev", {**GOOD, "GITOPS_APP_PRIVATE_KEY_SET": "false"})


def test_a_dry_run_does_not_need_the_key_flag() -> None:
    without_key = {name: value for name, value in GOOD.items() if name != "GITOPS_APP_PRIVATE_KEY_SET"}
    inputs.check("prod", {**without_key, "DRY_RUN": "true"})
    with pytest.raises(DeployError, match="GITOPS_APP_PRIVATE_KEY"):
        inputs.check("prod", {**without_key, "DRY_RUN": "false"})


def test_prod_needs_the_web_acl_parameter_name(monkeypatch: pytest.MonkeyPatch) -> None:
    real = cfn_deploy.load_parameters
    monkeypatch.setattr(
        cfn_deploy,
        "load_parameters",
        lambda env: {"Parameters": {**real(env)["Parameters"], "WafAclParameterName": ""}},
    )
    with pytest.raises(DeployError, match="WafAclParameterName"):
        inputs.check("prod", GOOD)
    inputs.check("dev", GOOD)


def test_main_prints_the_name_and_never_a_value(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {**GOOD, "ARGOCD_ADMIN_IDENTITY_ID": "bad-value-123"}.items():
        monkeypatch.setenv(name, value)
    assert inputs.main(["check", "--env", "dev"]) == 1
    out = capsys.readouterr().out
    assert "ARGOCD_ADMIN_IDENTITY_ID" in out and "bad-value-123" not in out
    monkeypatch.setenv("ARGOCD_ADMIN_IDENTITY_ID", GOOD["ARGOCD_ADMIN_IDENTITY_ID"])
    assert inputs.main(["check", "--env", "dev"]) == 0


def test_resolve_reads_the_baseline_parameter_masks_and_exports_it(
    tmp_path: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.on("ssm get-parameter", Reply(CONNECTION + "\n"))
    target = tmp_path / "github.env"
    assert inputs.main(["resolve", "--env", "dev", "--github-env", str(target)]) == 0
    assert target.read_text(encoding="utf-8") == f"CFN_PARAM_CodeConnectionArn={CONNECTION}\n"
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"::add-mask::{CONNECTION}"  # the only line that holds it is the mask command
    assert out.count(CONNECTION) == 1 and "123456789012" not in out.replace(CONNECTION, "")
    read = cli.called("ssm get-parameter")[0]
    assert read[read.index("--name") + 1] == "/baseline/codeconnections/github-connection-arn"


def test_resolve_uses_the_fallback_variable_without_calling_aws(
    tmp_path: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(inputs.FALLBACK, CONNECTION)
    target = tmp_path / "github.env"
    assert inputs.main(["resolve", "--env", "dev", "--github-env", str(target)]) == 0
    assert CONNECTION in target.read_text(encoding="utf-8") and not cli.calls


def test_resolve_refuses_a_malformed_or_unreadable_parameter(tmp_path: Path, cli: FakeCli) -> None:
    target = tmp_path / "github.env"
    cli.on("ssm get-parameter", Reply("None\n"))
    assert inputs.main(["resolve", "--env", "dev", "--github-env", str(target)]) == 1
    cli.on("ssm get-parameter", Reply("", returncode=254, stderr="AccessDenied"))
    assert inputs.main(["resolve", "--env", "dev", "--github-env", str(target)]) == 1
    assert not target.exists()
