"""Helpers of the Argo CD definition tests: render a manifest with fictitious deploy-time values, no cluster."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from string import Template
from typing import Any

import yaml

GITOPS = Path(__file__).resolve().parents[1]
REPO = GITOPS.parent

ENVS = ("dev", "prod")
Doc = dict[str, Any]

# The only 12-digit number a committed file may contain: the all-zero placeholder account
PLACEHOLDER_ACCOUNT = "0" * 12
ACCOUNT_LIKE = re.compile(r"(?<!\d)\d{12}(?!\d)")


def fictitious_values(env: str) -> dict[str, str]:
    """Deploy-time values as the register step would resolve them; never real ones."""
    cluster = f"eksc-useast2-oecalc-{env}"
    return {
        "CLUSTER_NAME": cluster,
        "CLUSTER_ARN": f"arn:aws:eks:us-east-2:{PLACEHOLDER_ACCOUNT}:cluster/{cluster}",
        "THIS_REPO_URL": f"https://codeconnections.us-east-2.amazonaws.com/git-http/{PLACEHOLDER_ACCOUNT}/us-east-2/example/this.git",
        "CONFIG_REPO_URL": f"https://codeconnections.us-east-2.amazonaws.com/git-http/{PLACEHOLDER_ACCOUNT}/us-east-2/example/config.git",
        "CAPABILITY_ROLE_ARN": f"arn:aws:iam::{PLACEHOLDER_ACCOUNT}:role/iamr-useast2-oecalc-eks-argocd-{env}",
    }


def render_text(text: str, env: str) -> list[Doc]:
    """Substitute every ${NAME} (a missing value raises) and parse the YAML documents."""
    rendered = Template(text).substitute(fictitious_values(env))
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def render_file(relative: str, env: str) -> list[Doc]:
    return render_text((GITOPS / relative).read_text(encoding="utf-8"), env)


def committed_files() -> list[Path]:
    """Every file under gitops/ except bytecode and caches."""
    return sorted(
        path
        for path in GITOPS.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and ".pytest_cache" not in path.parts
    )


def manifest_files() -> list[Path]:
    """Committed files that are not tests: the manifests and the README."""
    return [path for path in committed_files() if "tests" not in path.relative_to(GITOPS).parts]


def has_wildcard(value: Any) -> bool:
    """True when a `*` appears as a whole value anywhere in a parsed manifest (keys included)."""
    if isinstance(value, dict):
        return any(has_wildcard(k) or has_wildcard(v) for k, v in value.items())
    if isinstance(value, list):
        return any(has_wildcard(v) for v in value)
    return bool(value == "*")


# ---------------------------------------------------------------- root chart (helm)

ROOT_CHART = GITOPS / "root"
FIXTURES = GITOPS / "tests" / "fixtures" / "config"
HELM_MISSING = "helm is not on PATH: root chart tests are skipped (install helm 3.22.0 to run them)"
WAF_ARN = f"arn:aws:wafv2:us-east-2:{PLACEHOLDER_ACCOUNT}:regional/webacl/example/00000000-0000-0000-0000-000000000000"


def find_helm() -> str | None:
    return shutil.which("helm")


def stack_values(env: str) -> dict[str, str]:
    """The stack values that the register step passes as parameters of the root Application (fictitious)."""
    account = PLACEHOLDER_ACCOUNT
    values = {
        "image.repository": "registry.example.invalid/calc/app",
        "app.alertsTopicArn": f"arn:aws:sns:us-east-2:{account}:example-alerts",
        "app.appSecretArn": f"arn:aws:secretsmanager:us-east-2:{account}:secret:example-app",
        "app.masterSecretArn": f"arn:aws:secretsmanager:us-east-2:{account}:secret:example-master",
        "cursor.secretArn": f"arn:aws:secretsmanager:us-east-2:{account}:secret:example-cursor",
        "app.dbHost": "proxy.example.invalid",
        "app.dbInstanceHost": "instance.example.invalid",
        "app.dbName": "calculator",
        "app.allowedOrigin": f"https://{env}.example.invalid",
        "ingress.certificateArn": f"arn:aws:acm:us-east-2:{account}:certificate/example",
        "ingress.securityGroupId": "sg-0123456789abcdef0",
        "auth.userPoolId": "us-east-2_ExamplePool",
        "auth.appClientId": "exampleclientid123",
        "ingest.queueUrl": f"https://sqs.us-east-2.amazonaws.com/{account}/example-ingest",
        "ingest.bucketName": "example-ingest-bucket",
        "ingress.accessLogs.bucket": "example-alb-logs",
    }
    if env == "prod":
        values["ingress.wafAclArn"] = WAF_ARN
    return values


def root_args(
    env: str,
    set_values: dict[str, str] | None = None,
    drop: tuple[str, ...] = (),
    config: Path | None = None,
) -> list[str]:
    """Arguments after `helm template root <chart>`: environment file, configuration repository file, parameters."""
    fictitious = fictitious_values(env)
    parameters = {
        "repoUrl": fictitious["THIS_REPO_URL"],
        "clusterName": fictitious["CLUSTER_NAME"],
        "vpcId": "vpc-0123456789abcdef0",
        **{f"stack.{key}": value for key, value in stack_values(env).items()},
        **(set_values or {}),
    }
    args = [
        "-f",
        str(ROOT_CHART / f"values-{env}.yaml"),
        "-f",
        str(config or FIXTURES / "eks" / env / "values.yaml"),
    ]
    for key, value in parameters.items():
        if key not in drop:
            args += ["--set-string", f"{key}={value}"]
    return args


def run_helm(command: str, chart: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    helm = find_helm()
    assert helm is not None, HELM_MISSING
    release = ["root"] if command == "template" else []
    return subprocess.run(  # noqa: S603 - fixed arguments, helm found on PATH
        [helm, command, *release, str(chart), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def render_root(
    env: str,
    set_values: dict[str, str] | None = None,
    drop: tuple[str, ...] = (),
    config: Path | None = None,
) -> list[Doc]:
    result = run_helm("template", ROOT_CHART, root_args(env, set_values, drop, config))
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]
