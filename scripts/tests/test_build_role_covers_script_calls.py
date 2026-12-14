"""Every `aws` call of the scripts that run inside the deployment build must be allowed by the build role.

The role (templates/deploy.yaml, DeployRole) is a narrow inline policy. The script tests fake `aws`, so a missing
permission is invisible to them (an AccessDenied once would have stopped `unregister` whenever Argo CD exists).
The scripts are the ones the buildspec dispatches (read from scripts/buildspec.yml) plus the buildspec itself.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

import pytest
from test_templates_m2 import as_list, load_cfn
from test_templates_m3_deploy import raw_statements

REPO = Path(__file__).resolve().parents[2]
BUILDSPEC = REPO / "scripts" / "buildspec.yml"

# CLI (service, command) -> IAM action it needs. A call that is not in this table fails the test: add it here and
# grant the action in templates/deploy.yaml.
CLI_TO_ACTION = {
    ("s3", "cp"): "s3:GetObject",
    ("eks", "update-kubeconfig"): "eks:DescribeCluster",
    ("eks", "describe-capability"): "eks:DescribeCapability",
    ("cloudformation", "describe-stacks"): "cloudformation:DescribeStacks",
    ("ssm", "get-parameter"): "ssm:GetParameter",
    ("ssm", "put-parameter"): "ssm:PutParameter",
    ("ssm", "add-tags-to-resource"): "ssm:AddTagsToResource",
    ("elbv2", "describe-load-balancers"): "elasticloadbalancing:DescribeLoadBalancers",
}

# `aws <service> <command>` and the helper that forwards its arguments to aws (`aws_read <service> <command>`)
CALL = re.compile(r"(?<![\w./-])(?:aws|aws_read)[ \t]+([a-z][a-z0-9]*)[ \t]+([a-z][a-z0-9-]*)(?![\w-])")


def dispatched_scripts() -> list[Path]:
    text = BUILDSPEC.read_text(encoding="utf-8")
    names = sorted(set(re.findall(r'script="(scripts/[\w./-]+)"', text)))
    assert names, "the buildspec dispatches no script"
    return [REPO / name for name in names]


def calls_in(path: Path) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        code = line.split("#", 1)[0] if line.lstrip().startswith("#") else line
        if not code.strip():
            continue
        found.update(CALL.findall(code))
    return found


def allowed_actions(deploy: dict[str, Any]) -> list[str]:
    actions: list[str] = []
    for entry in raw_statements(deploy, "DeployRole"):
        branches = entry["Fn::If"][1:] if "Fn::If" in entry else [entry]
        for statement in branches:
            if isinstance(statement, dict) and "Action" in statement:
                actions += as_list(statement["Action"])
    return actions


def is_allowed(action: str, allowed: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(action.lower(), pattern.lower()) for pattern in allowed)


@pytest.fixture(scope="module")
def deploy() -> dict[str, Any]:
    return load_cfn("deploy.yaml")


def test_the_dispatched_scripts_are_the_expected_ones() -> None:
    names = {p.name for p in dispatched_scripts()}
    assert {"helm_addons.sh", "argocd_register.sh", "argocd_status.sh", "argocd_unregister.sh"} <= names


def test_the_extraction_finds_the_known_calls() -> None:
    assert ("eks", "describe-capability") in calls_in(REPO / "scripts" / "argocd_unregister.sh")
    assert ("elbv2", "describe-load-balancers") in calls_in(REPO / "scripts" / "argocd_status.sh")
    assert ("cloudformation", "describe-stacks") in calls_in(REPO / "scripts" / "argocd_register.sh")


def test_every_aws_call_of_the_build_is_in_the_mapping_table() -> None:
    unmapped = {
        f"{path.name}: aws {service} {command}"
        for path in [*dispatched_scripts(), BUILDSPEC]
        for service, command in calls_in(path)
        if (service, command) not in CLI_TO_ACTION
    }
    assert not unmapped, f"add these calls to CLI_TO_ACTION and to the build role: {sorted(unmapped)}"


def test_the_build_role_allows_every_aws_call_of_the_build(deploy: dict[str, Any]) -> None:
    allowed = allowed_actions(deploy)
    missing = sorted(
        {
            f"{path.name}: aws {service} {command} needs {CLI_TO_ACTION[(service, command)]}"
            for path in [*dispatched_scripts(), BUILDSPEC]
            for service, command in calls_in(path)
            if (service, command) in CLI_TO_ACTION and not is_allowed(CLI_TO_ACTION[(service, command)], allowed)
        }
    )
    assert not missing, f"DeployRole in templates/deploy.yaml lacks: {missing}"


def test_describe_capability_is_scoped_to_the_argocd_capability_of_this_cluster(deploy: dict[str, Any]) -> None:
    statements = [
        s
        for s in raw_statements(deploy, "DeployRole")
        if "Sid" in s and "eks:DescribeCapability" in as_list(s["Action"])
    ]
    assert len(statements) == 1
    assert as_list(statements[0]["Action"]) == ["eks:DescribeCapability"]
    resource = str(statements[0]["Resource"])
    # arn:<partition>:eks:<region>:<account>:capability/<cluster>/<type>/<capability name>/<uuid>
    assert ":capability/" in resource and "ClusterName" in resource and "ekscp-" in resource
    assert "*" in resource and resource != "*"
