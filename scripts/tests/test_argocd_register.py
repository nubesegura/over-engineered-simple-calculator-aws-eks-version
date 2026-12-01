"""Tests of scripts/argocd_register.sh (task I4.4) with fake aws, helm and kubectl executables: no cluster, no AWS."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import BASH, REPO, gitops_module, needs_bash

NAMESPACES = gitops_module("register_order").NAMESPACES
REGISTER_STEPS = gitops_module("register_order").REGISTER_STEPS
SCRIPT = REPO / "scripts" / "argocd_register.sh"
GITOPS = REPO / "gitops"
ACCOUNT = "123456789012"
COMMIT = "d" * 40
CONNECTION = f"arn:aws:codeconnections:us-east-2:{ACCOUNT}:connection/00000000-0000-0000-0000-000000000000"

# The keys of the former Helm path (scripts/helm_deploy.sh, now removed), in the names of the chart
HELM_DEPLOY_KEYS = {
    "image.repository",
    "app.alertsTopicArn",
    "app.appSecretArn",
    "app.masterSecretArn",
    "cursor.secretArn",
    "app.dbHost",
    "app.dbInstanceHost",
    "app.dbName",
    "app.allowedOrigin",
    "ingress.certificateArn",
    "ingress.securityGroupId",
    "auth.userPoolId",
    "auth.appClientId",
    "ingest.queueUrl",
    "ingest.bucketName",
    "ingress.wafAclArn",
    "ingress.accessLogs.bucket",
}

# stack output or SSM name -> value (all fictitious); the key the script names in a failure is in KEYS_BY_SOURCE
OUTPUTS = {
    "AlertsTopicArn": f"arn:aws:sns:us-east-2:{ACCOUNT}:example-alerts",
    "AppSecretArn": f"arn:aws:secretsmanager:us-east-2:{ACCOUNT}:secret:example-app",
    "MasterSecretArn": f"arn:aws:secretsmanager:us-east-2:{ACCOUNT}:secret:example-master",
    "CursorSecretArn": f"arn:aws:secretsmanager:us-east-2:{ACCOUNT}:secret:example-cursor",
    "ProxyEndpoint": "proxy.example.invalid",
    "EndpointAddress": "instance.example.invalid",
    "DbName": "calculator",
    "AlbSecurityGroupId": "sg-0123456789abcdef0",
    "IngestQueueUrl": f"https://sqs.us-east-2.amazonaws.com/{ACCOUNT}/example-ingest",
    "IngestBucketName": "example-ingest-bucket",
    "AlbLogBucketName": "example-alb-logs",
    "VpcId": "vpc-0123456789abcdef0",
    "ClusterArn": f"arn:aws:eks:us-east-2:{ACCOUNT}:cluster/eksc-useast2-oecalc-dev",
    "RoleArn": f"arn:aws:iam::{ACCOUNT}:role/iamr-useast2-oecalc-eks-argocd-dev",
}
PARAMETERS = {
    "/oecalc/dev/api-certificate-arn": f"arn:aws:acm:us-east-2:{ACCOUNT}:certificate/example",
    "/oecalc/dev/waf-acl": f"arn:aws:wafv2:us-east-2:{ACCOUNT}:regional/webacl/example/0000",
    "/baseline/connection": CONNECTION,
}
REQUIRED_SOURCES = [
    *(name for name in OUTPUTS if name != "AlbLogBucketName"),
    "/oecalc/dev/api-certificate-arn",
    "/baseline/connection",
]

FAKE_AWS = (
    r"""#!/usr/bin/env bash
echo "aws $*" >> "$CALL_LOG"
args="$*"
lookup() {
  [ "$1" != "${FAKE_DENY:-}" ] || {
    echo "An error occurred (AccessDenied) for arn:aws:iam::123456789012:role/x" >&2
    exit 254
  }
  [ "$1" != "${FAKE_MISSING:-}" ] || { echo None; exit 0; }
  case "$1" in
"""
    + "\n".join(f'    {name}) echo "{value}" ;;' for name, value in {**OUTPUTS, **PARAMETERS}.items())
    + r"""
    *) exit 255 ;;
  esac
}
if [ "$1" = "ssm" ] && [ "$2" = "get-parameter" ]; then lookup "$4"; exit 0; fi
key="$(printf '%s' "$args" | sed -n "s/.*OutputKey=='\([A-Za-z]*\)'.*/\1/p")"
lookup "$key"
"""
)
FAKE_HELM = r"""#!/usr/bin/env bash
echo "helm $*" >> "$CALL_LOG"
case " $* " in *" --all "*) [ "$1 $2" != "list --all-namespaces" ] || printf '%s' "${FAKE_RELEASES:-}" ;; esac
exit 0
"""
# Records what each apply sends: the manifests, with a marker line per apply
FAKE_KUBECTL = r"""#!/usr/bin/env bash
echo "kubectl $*" >> "$CALL_LOG"
if [ "$1" = "apply" ]; then
  echo "--- apply" >> "$APPLIED_LOG"
  cat "$3" >> "$APPLIED_LOG"
  echo >> "$APPLIED_LOG"
  if [ -n "${FAKE_APPLY_FAIL:-}" ]; then echo "error from arn:aws:iam::123456789012:role/x" >&2; exit 1; fi
  echo "configured"
fi
exit 0
"""

BASE_ENV = {
    "ENV_TYPE": "dev",
    "CONTEXT": "oecalc",
    "REGION_CODE": "useast2",
    "CLUSTER_NAME": "eksc-useast2-oecalc-dev",
    "REPOSITORY_URI": f"{ACCOUNT}.dkr.ecr.us-east-2.amazonaws.com/example",
    "AWS_REGION": "us-east-2",
    "TAG_REPO_NAME": "example-repo",
    "GITHUB_ORGANIZATION": "example-org",
    "CONFIG_REPOSITORY_NAME": "example-gitops",
    "SOURCE_COMMIT": COMMIT,
    "CONNECTION_PARAMETER": "/baseline/connection",
    "WEB_ORIGIN": "https://dev.example.invalid",
    "COGNITO_USER_POOL_ID": "us-east-2_ExamplePool",
    "COGNITO_APP_CLIENT_ID": "exampleclientid123",
    "WAF_ACL_PARAMETER": "/oecalc/dev/waf-acl",
}


class Run:
    def __init__(self, result: subprocess.CompletedProcess[str], log: Path, applied: Path) -> None:
        self.result = result
        self.calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        self.applied = applied.read_text(encoding="utf-8") if applied.exists() else ""
        self.output = result.stdout + result.stderr

    @property
    def ok(self) -> bool:
        return self.result.returncode == 0

    def applies(self) -> list[dict[str, Any]]:
        """Every applied object, in order."""
        documents: list[dict[str, Any]] = []
        for chunk in self.applied.split("--- apply\n")[1:]:
            documents.extend(doc for doc in yaml.safe_load_all(chunk) if doc)
        return documents


@pytest.fixture
def run_script(tmp_path: Path) -> Any:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("aws", FAKE_AWS), ("helm", FAKE_HELM), ("kubectl", FAKE_KUBECTL)):
        (bin_dir / name).write_text(text, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    counter = {"n": 0}

    def run(**overrides: str | None) -> Run:
        assert BASH is not None
        counter["n"] += 1
        log = tmp_path / f"calls-{counter['n']}.log"
        applied = tmp_path / f"applied-{counter['n']}.yaml"
        tmp_dir = tmp_path / f"tmp-{counter['n']}"
        tmp_dir.mkdir()
        env = {**os.environ, **BASE_ENV, "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}"}
        env.update({"CALL_LOG": log.as_posix(), "APPLIED_LOG": applied.as_posix(), "TMPDIR": tmp_dir.as_posix()})
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        result = subprocess.run(
            [BASH, SCRIPT.relative_to(REPO).as_posix()], cwd=REPO, env=env, capture_output=True, text=True, check=False
        )
        outcome = Run(result, log, applied)
        assert list(tmp_dir.iterdir()) == [], "rendered files must be removed on exit"
        return outcome

    return run


def kinds_of(files: tuple[str, ...]) -> list[str]:
    return [
        doc["kind"]
        for relative in files
        for doc in yaml.safe_load_all(re.sub(r"\$\{\w+\}", "x", (GITOPS / relative).read_text(encoding="utf-8")))
        if doc
    ]


@needs_bash
def test_the_objects_are_applied_in_the_order_of_register_order(run_script: Any) -> None:
    run = run_script()
    assert run.ok, run.output
    expected: list[str] = []
    for step, files in REGISTER_STEPS:
        if step == "namespaces":
            expected += ["Namespace"] * len(NAMESPACES)
        elif step == "root-application":
            expected += ["Application"]
        else:
            expected += kinds_of(files)
    assert [doc["kind"] for doc in run.applies()] == expected


@needs_bash
def test_both_namespaces_carry_their_pod_security_labels(run_script: Any) -> None:
    run = run_script()
    namespaces = {
        doc["metadata"]["name"]: doc["metadata"]["labels"] for doc in run.applies() if doc["kind"] == "Namespace"
    }
    assert namespaces == NAMESPACES


def test_the_script_lists_the_same_steps_and_namespaces_as_register_order() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    steps = re.search(r"REGISTER_STEPS=\((.*?)\n\)", text, re.DOTALL)
    assert steps is not None
    parsed = tuple(
        (name, tuple(files.split()))
        for name, files in (line.strip().strip('"').split("|") for line in steps[1].strip().splitlines())
    )
    assert parsed == REGISTER_STEPS
    block = re.search(r"\nNAMESPACES=\((.*?)\n\)", text, re.DOTALL)
    assert block is not None
    in_script = {
        fields[0]: dict(label.split("=") for label in fields[1:])
        for fields in (line.strip().strip('"').split() for line in block[1].strip().splitlines())
    }
    assert in_script == NAMESPACES


@needs_bash
def test_every_value_of_helm_deploy_reaches_the_root_parameters(run_script: Any) -> None:
    run = run_script()
    root = next(doc for doc in run.applies() if doc["kind"] == "Application")
    parameters = {p["name"]: p["value"] for p in root["spec"]["sources"][0]["helm"]["parameters"]}
    stack = {name.removeprefix("stack.") for name in parameters if name.startswith("stack.")}
    assert stack == HELM_DEPLOY_KEYS
    assert {"repoUrl", "clusterName", "vpcId"} <= set(parameters)
    assert all(p["forceString"] for p in root["spec"]["sources"][0]["helm"]["parameters"])
    assert parameters["stack.app.dbHost"] == "proxy.example.invalid"
    assert parameters["stack.ingress.wafAclArn"] == PARAMETERS["/oecalc/dev/waf-acl"]


def test_the_stack_keys_match_the_root_chart() -> None:
    helpers = (GITOPS / "root" / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    chart_keys: set[str] = set()
    for name in ("required", "optional"):
        match = re.search(rf"\${name} := list (.*?) -\}}\}}", helpers)
        assert match is not None
        chart_keys |= set(re.findall(r'"([^"]+)"', match[1]))
    assert chart_keys == HELM_DEPLOY_KEYS


@needs_bash
def test_the_root_application_reads_the_chart_at_the_source_commit_and_the_configuration_repository(
    run_script: Any,
) -> None:
    root = next(doc for doc in run_script().applies() if doc["kind"] == "Application")
    chart, config = root["spec"]["sources"]
    assert root["metadata"]["name"] == "root-eks-dev" and root["spec"]["project"] == "root"
    assert chart["targetRevision"] == COMMIT and chart["path"] == "gitops/root"
    assert chart["helm"]["valueFiles"] == ["values-dev.yaml", "$values/eks/dev/values.yaml"]
    assert config["ref"] == "values"
    assert chart["repoURL"].endswith(
        f"/{ACCOUNT}/us-east-2/00000000-0000-0000-0000-000000000000/example-org/example-repo.git"
    )
    assert config["repoURL"].endswith("/example-org/example-gitops.git")


@needs_bash
def test_the_cluster_secret_and_the_rbac_use_the_resolved_values(run_script: Any) -> None:
    applied = run_script().applies()
    secret = next(doc for doc in applied if doc["kind"] == "Secret")
    assert secret["stringData"] == {"name": "eksc-useast2-oecalc-dev", "server": OUTPUTS["ClusterArn"]}
    binding = next(doc for doc in applied if doc["kind"] == "ClusterRoleBinding")
    assert binding["subjects"][0]["name"] == f"eks-access-entry:{OUTPUTS['RoleArn']}"


@needs_bash
def test_optional_values_may_be_absent(run_script: Any) -> None:
    run = run_script(WAF_ACL_PARAMETER=None, FAKE_MISSING="AlbLogBucketName")
    assert run.ok, run.output
    root = next(doc for doc in run.applies() if doc["kind"] == "Application")
    names = {p["name"] for p in root["spec"]["sources"][0]["helm"]["parameters"]}
    assert "stack.ingress.wafAclArn" not in names and "stack.ingress.accessLogs.bucket" not in names


@needs_bash
@pytest.mark.parametrize("source", REQUIRED_SOURCES)
def test_a_missing_value_fails_before_any_cluster_change_without_printing_values(run_script: Any, source: str) -> None:
    run = run_script(FAKE_MISSING=source)
    assert not run.ok
    assert "is missing" in run.output
    assert not any(call.startswith("kubectl") for call in run.calls)
    for value in [*OUTPUTS.values(), *PARAMETERS.values()]:
        assert value not in run.output
    assert ACCOUNT not in run.output


@needs_bash
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("WEB_ORIGIN", "https://dev.example.invalid/path"),
        ("WEB_ORIGIN", "http://dev.example.invalid"),
        ("COGNITO_USER_POOL_ID", "nounderscore"),
        ("COGNITO_APP_CLIENT_ID", "Not Valid"),
    ],
)
def test_a_plain_value_of_the_wrong_format_fails_naming_the_variable_only(
    run_script: Any, name: str, value: str
) -> None:
    run = run_script(**{name: value})
    assert not run.ok
    assert name in run.output
    assert value not in run.output
    assert not run.calls


@needs_bash
def test_only_the_connection_and_the_web_acl_are_read_by_name_from_ssm(run_script: Any) -> None:
    run = run_script()
    named = {call.split("--name ")[1].split()[0] for call in run.calls if call.startswith("aws ssm get-parameter")}
    assert named == {"/oecalc/dev/api-certificate-arn", "/baseline/connection", "/oecalc/dev/waf-acl"}


@needs_bash
@pytest.mark.parametrize("release", ["calculator", "aws-load-balancer-controller"])
def test_an_old_release_stops_the_run_before_any_apply(run_script: Any, release: str) -> None:
    run = run_script(FAKE_RELEASES=f"cluster-autoscaler\n{release}\n")
    assert not run.ok
    assert "run Destroy DEV first" in run.output
    assert not any(call.startswith(("kubectl", "aws")) for call in run.calls)


@needs_bash
def test_the_old_path_guard_lists_releases_in_every_state(run_script: Any) -> None:
    run = run_script(FAKE_RELEASES="calculator\n")
    assert any(call.startswith("helm list") and " --all " in f"{call} " for call in run.calls)
    assert not run.ok


@needs_bash
def test_an_aws_error_is_shown_redacted_and_not_reported_as_a_missing_value(run_script: Any) -> None:
    run = run_script(FAKE_DENY="/baseline/connection")
    assert not run.ok
    assert "AccessDenied" in run.output and "could not be read" in run.output
    assert "is missing" not in run.output
    assert ACCOUNT not in run.output
    assert not any(call.startswith("kubectl") for call in run.calls)


@needs_bash
def test_a_failing_kubectl_apply_stops_the_run(run_script: Any) -> None:
    run = run_script(FAKE_APPLY_FAIL="1")
    assert not run.ok
    assert "Registered" not in run.output
    assert ACCOUNT not in run.output
    assert sum(call.startswith("kubectl apply") for call in run.calls) == 1


@needs_bash
def test_the_render_step_substitutes_only_the_five_placeholders(run_script: Any, tmp_path: Path) -> None:
    gitops = tmp_path / "gitops-copy"
    shutil.copytree(GITOPS, gitops)
    with (gitops / "rbac" / "read.yaml").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("# ${LEAKED_VALUE}\n")
    run = run_script(GITOPS_DIR=gitops.as_posix(), LEAKED_VALUE="must-not-appear")
    assert not run.ok
    assert "cannot render rbac/read.yaml" in run.output
    assert "must-not-appear" not in run.output + run.applied


@needs_bash
def test_a_cluster_autoscaler_release_does_not_stop_the_run(run_script: Any) -> None:
    run = run_script(FAKE_RELEASES="cluster-autoscaler\ncalculator-tools\n")
    assert run.ok, run.output


@needs_bash
def test_a_second_run_applies_the_same_objects(run_script: Any) -> None:
    first, second = run_script(), run_script()
    assert first.ok and second.ok
    assert first.applies() == second.applies()
    assert first.applies()


@needs_bash
@pytest.mark.parametrize(
    "name",
    ["ENV_TYPE", "SOURCE_COMMIT", "CONNECTION_PARAMETER", "GITHUB_ORGANIZATION", "WEB_ORIGIN", "COGNITO_USER_POOL_ID"],
)
def test_a_missing_environment_name_is_named(run_script: Any, name: str) -> None:
    run = run_script(**{name: None})
    assert not run.ok
    assert name in run.output
    assert run.calls == []


@needs_bash
def test_a_bad_source_commit_is_refused(run_script: Any) -> None:
    run = run_script(SOURCE_COMMIT="main")
    assert not run.ok and run.calls == []


def test_the_script_has_no_set_x_and_never_prints_a_value() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"set\s+-[a-z]*x", text)
    for line in text.splitlines():
        if re.search(r"\b(echo|printf|cat|tee)\b|<<", line) and "printf -v" not in line and '<<< "$entry"' not in line:
            assert not re.search(r"values\[|\$\{!|\$value\b|\$\{value\}|STACKVALUE|_URL|_ARN", line), line
