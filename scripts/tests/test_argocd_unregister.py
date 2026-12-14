"""Tests of scripts/argocd_unregister.sh (task I6.1) with fake kubectl, helm and aws executables: no cluster, no AWS.

The fake kubectl keeps the objects of the cluster in a text file ("<namespace> <kind> <name>", "-" for cluster-wide
objects), so that each step can be checked by what it leaves behind.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import BASH, REPO, gitops_module, needs_bash

SCRIPT = REPO / "scripts" / "argocd_unregister.sh"
GITOPS = REPO / "gitops"
NAMESPACES = tuple(gitops_module("register_order").NAMESPACES)
CLUSTER = "eksc-useast2-oecalc-dev"
STEPS = ("root", "calculator", "autoscaler", "platform", "leftovers")

FAKE_KUBECTL = r"""#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["CALL_LOG"], "a", encoding="utf-8") as log:
    log.write("kubectl " + " ".join(args) + "\n")
state = Path(os.environ["STATE"])
calls = Path(os.environ["STATE"] + ".calls")
count = int(calls.read_text()) + 1 if calls.exists() else 1
calls.write_text(str(count))
if os.environ.get("FAKE_FAIL_AFTER") and count > int(os.environ["FAKE_FAIL_AFTER"]) and "get" in args:
    print("Unable to connect to the server: net/http: TLS handshake timeout", file=sys.stderr)
    sys.exit(1)
patched = Path(os.environ["STATE"] + ".patched")
objects = [line.split() for line in state.read_text(encoding="utf-8").splitlines() if line.strip()]
stuck = set(os.environ.get("FAKE_STUCK", "").split())
namespace, positional, flags, index = "-", [], [], 0
while index < len(args):
    arg = args[index]
    if arg in ("--namespace", "-o", "--type", "-p"):
        if arg == "--namespace":
            namespace = args[index + 1]
        index += 2
        continue
    (flags if arg.startswith("-") else positional).append(arg)
    index += 1
if os.environ.get("FAKE_DOWN") and positional[:2] != ["get", "crd"]:
    sys.exit(1)
verb, kind = positional[0], positional[1].split(".")[0] if len(positional) > 1 else ""
name = positional[2] if len(positional) > 2 else None
if verb == "get" and kind == "crd":
    if os.environ.get("FAKE_CRD_ERROR"):
        print("Unable to connect to the server: dial tcp", file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_NO_CRD"):
        print('Error from server (NotFound): customresourcedefinitions "x" not found', file=sys.stderr)
        sys.exit(1)
    print("customresourcedefinition/applications.argoproj.io")
    sys.exit(0)
if verb == "get" and kind == "namespace" and name == "kube-system":
    sys.exit(1 if os.environ.get("FAKE_DOWN") else 0)


def matches(obj: list[str]) -> bool:
    in_scope = "--all-namespaces" in flags or obj[0] == namespace
    return obj[1] == kind and in_scope and (name is None or obj[2] == name)


def save(remaining: list[list[str]]) -> None:
    state.write_text("".join(" ".join(o) + "\n" for o in remaining), encoding="utf-8")


if verb == "get" and os.environ.get("FAKE_NO_TGB") and kind == "targetgroupbindings":
    print('error: the server doesn\'t have a resource type "targetgroupbindings"', file=sys.stderr)
    sys.exit(1)
if verb == "get":
    for obj in objects:
        if matches(obj):
            print(f"{obj[1]}/{obj[2]}")
elif verb == "patch":
    # the finalizer of the Application is removed: from now on a delete does not cascade (real kubectl semantics)
    with patched.open("a", encoding="utf-8") as handle:
        handle.write(f"{kind}/{name}\n")
elif verb == "delete":
    removed = [o for o in objects if matches(o) and f"{o[1]}/{o[2]}" not in stuck]
    if "--all" in flags:
        kinds = ("ingresses", "targetgroupbindings") if kind == "ingresses" else (kind,)
        removed = [o for o in objects if o[0] == namespace and o[1] in kinds]
    finalizer_left = f"{kind}/{name}" not in (patched.read_text(encoding="utf-8") if patched.exists() else "")
    if kind == "application" and "--cascade=orphan" not in flags and finalizer_left:
        owned = {"calculator": ("calculator", ("deployments", "ingresses", "targetgroupbindings")),
                 "platform": ("aws-load-balancer-controller", ("deployments",))}.get(name or "")
        if owned:
            removed += [o for o in objects if o[0] == owned[0] and o[1] in owned[1] and f"{o[1]}/{o[2]}" not in stuck]
    if kind == "namespace" and name:
        removed += [o for o in objects if o[0] == name]
    for obj in removed:
        print(f"{obj[1]}/{obj[2]} deleted")
    save([o for o in objects if o not in removed])
sys.exit(0)
"""
FAKE_HELM = r"""#!/usr/bin/env bash
echo "helm $*" >> "$CALL_LOG"
if [ "$1" = "list" ]; then
  [ -z "${FAKE_DOWN:-}" ] || exit 1
  for release in $FAKE_RELEASES; do
    case "$*" in *"^${release}\$"*) echo "$release" ;; esac
  done
fi
if [ "$1" = "uninstall" ] && [ -n "${FAKE_UNINSTALL_FAILS:-}" ]; then exit 1; fi
exit 0
"""
FAKE_AWS = r"""#!/usr/bin/env bash
echo "aws $*" >> "$CALL_LOG"
case "${FAKE_CAPABILITY:-ACTIVE}" in
  ACTIVE | DELETING | CREATING | UPDATING | FAILED | DELETE_FAILED) echo "${FAKE_CAPABILITY:-ACTIVE}" ;;
  MISSING) echo "An error occurred (ResourceNotFoundException) when calling DescribeCapability" >&2; exit 254 ;;
  *) echo "An error occurred (AccessDeniedException) for arn:aws:iam::123456789012:role/x" >&2; exit 254 ;;
esac
"""

FULL_ENVIRONMENT = [
    "argocd application root-eks-dev",
    "argocd application calculator",
    "argocd application platform",
    *(f"argocd appproject {name}" for name in ("default", "calculator", "platform", "root")),
    f"argocd secret cluster-{CLUSTER}",
    "argocd configmap argocd-notifications-cm",
    "- namespace calculator",
    "- namespace aws-load-balancer-controller",
    "calculator deployments web",
    "calculator ingresses calculator-api",
    "calculator targetgroupbindings web-tgb",
    "calculator jobs migrate",
    "calculator networkpolicies migrate",
    "calculator serviceaccounts migrate",
    "calculator roles oecalc-argocd-calculator",
    "aws-load-balancer-controller deployments aws-load-balancer-controller",
    "aws-load-balancer-controller roles oecalc-argocd-platform",
    "- clusterrole oecalc-argocd-cluster",
    "- clusterrolebinding oecalc-argocd-cluster",
    "- clusterrole oecalc-argocd-read",
    "- clusterrolebinding oecalc-argocd-read",
]
NO_INGRESS = [line for line in FULL_ENVIRONMENT if " ingresses " not in line]


class Run:
    def __init__(self, result: subprocess.CompletedProcess[str], log: Path, state: Path) -> None:
        self.result = result
        self.calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        self.left = {" ".join(line.split()) for line in state.read_text(encoding="utf-8").splitlines() if line.strip()}
        self.output = result.stdout + result.stderr

    @property
    def ok(self) -> bool:
        return self.result.returncode == 0

    def has(self, namespace: str, kind: str, name: str) -> bool:
        return f"{namespace} {kind} {name}" in self.left

    def index(self, fragment: str) -> int:
        return next(i for i, call in enumerate(self.calls) if fragment in call)


@pytest.fixture
def run_script(tmp_path: Path) -> Any:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("kubectl", FAKE_KUBECTL), ("helm", FAKE_HELM), ("aws", FAKE_AWS)):
        (bin_dir / name).write_text(text, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    counter = {"n": 0}

    def run(step: str, objects: list[str] | None = None, **overrides: str | None) -> Run:
        assert BASH is not None
        counter["n"] += 1
        log = tmp_path / f"calls-{counter['n']}.log"
        state = tmp_path / f"objects-{counter['n']}.txt"
        state.write_text(
            "".join(f"{line}\n" for line in (FULL_ENVIRONMENT if objects is None else objects)), encoding="utf-8"
        )
        tmp_dir = tmp_path / f"tmp-{counter['n']}"
        tmp_dir.mkdir()
        env = {
            **os.environ,
            "ENV_TYPE": "dev",
            "CLUSTER_NAME": CLUSTER,
            "CONTEXT": "oecalc",
            "REGION_CODE": "useast2",
            "POLL_SECONDS": "0",
            "UNREGISTER_TIMEOUT_SECONDS": "5",
            "FAKE_RELEASES": "cluster-autoscaler",
            "CALL_LOG": log.as_posix(),
            "STATE": state.as_posix(),
            "TMPDIR": tmp_dir.as_posix(),
            "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}",
        }
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        result = subprocess.run(
            [BASH, SCRIPT.relative_to(REPO).as_posix(), "--step", step],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert list(tmp_dir.iterdir()) == [], "temporary files must be removed on exit"
        return Run(result, log, state)

    return run


# ---------------------------------------------------------------- each step in isolation
@needs_bash
def test_root_is_deleted_without_cascade_and_leaves_the_other_applications(run_script: Any) -> None:
    run = run_script("root")
    assert run.ok, run.output
    assert not run.has("argocd", "application", "root-eks-dev")
    assert run.has("argocd", "application", "calculator") and run.has("argocd", "application", "platform")
    patch = run.index("patch application root-eks-dev")
    delete = run.index("delete application root-eks-dev")
    assert patch < delete and "--cascade=orphan" in run.calls[delete]


@needs_bash
def test_calculator_is_deleted_with_cascade_and_the_wait_ends_when_workloads_and_the_load_balancer_are_gone(
    run_script: Any,
) -> None:
    run = run_script("calculator")
    assert run.ok, run.output
    assert not run.has("argocd", "application", "calculator")
    for kind, name in (("deployments", "web"), ("ingresses", "calculator-api"), ("targetgroupbindings", "web-tgb")):
        assert not run.has("calculator", kind, name)
    assert run.has("argocd", "application", "platform")  # the controller stays until its own step
    assert not [c for c in run.calls if "orphan" in c or "patch" in c]


@needs_bash
def test_autoscaler_uninstalls_only_its_release_and_waits(run_script: Any) -> None:
    run = run_script("autoscaler")
    assert run.ok, run.output
    uninstalls = [c for c in run.calls if c.startswith("helm uninstall")]
    assert len(uninstalls) == 1 and uninstalls[0].split()[2] == "cluster-autoscaler" and "--wait" in uninstalls[0]
    assert not [c for c in run.calls if c.startswith("kubectl") and " delete " in c]


@needs_bash
def test_autoscaler_that_is_not_installed_is_skipped_and_a_failed_uninstall_stops(run_script: Any) -> None:
    run = run_script("autoscaler", FAKE_RELEASES="")
    assert run.ok and "not installed in kube-system: skipped" in run.output
    assert not [c for c in run.calls if c.startswith("helm uninstall")]
    failed = run_script("autoscaler", FAKE_UNINSTALL_FAILS="1")
    assert not failed.ok and "cannot uninstall cluster-autoscaler" in failed.output
    down = run_script("autoscaler", FAKE_DOWN="1")
    assert not down.ok


@needs_bash
def test_platform_is_deleted_and_the_controller_is_gone(run_script: Any) -> None:
    run = run_script("platform", objects=NO_INGRESS)
    assert run.ok, run.output
    assert not run.has("argocd", "application", "platform")
    assert not run.has("aws-load-balancer-controller", "deployments", "aws-load-balancer-controller")
    assert run.has("argocd", "application", "calculator")


@needs_bash
def test_leftovers_reports_and_removes_the_objects_that_register_applied(run_script: Any) -> None:
    run = run_script("leftovers")
    assert run.ok, run.output
    for name in ("calculator", "platform", "root"):
        assert not run.has("argocd", "appproject", name)
    assert not run.has("argocd", "secret", f"cluster-{CLUSTER}")
    for name in ("oecalc-argocd-cluster", "oecalc-argocd-read", "oecalc-operator-argocd-read"):
        assert not run.has("-", "clusterrole", name) and not run.has("-", "clusterrolebinding", name)
    for namespace in NAMESPACES:
        assert not run.has("-", "namespace", namespace)
    assert not [line for line in run.left if line.startswith(("calculator ", "aws-load-balancer-controller "))]
    for reported in ("appproject/calculator", "secret/cluster-", "jobs/migrate", "networkpolicies/migrate"):
        assert reported in run.output
    # what belongs to the capability stays: the built-in project and the notifications ConfigMap
    assert run.has("argocd", "appproject", "default") and run.has("argocd", "configmap", "argocd-notifications-cm")


# ---------------------------------------------------------------- without the capability or without Argo CD
@needs_bash
def test_calculator_without_the_capability_deletes_the_ingress_first_and_then_drops_the_finalizers(
    run_script: Any,
) -> None:
    run = run_script("calculator", FAKE_CAPABILITY="MISSING")
    assert run.ok, run.output
    ingress = run.index("delete ingresses --all")
    patch = run.index("patch application calculator")
    delete = run.index("delete application calculator")
    assert ingress < patch < delete
    assert not run.has("calculator", "ingresses", "calculator-api") and not run.has(
        "argocd", "application", "calculator"
    )


@needs_bash
def test_a_capability_that_is_being_deleted_counts_as_missing(run_script: Any) -> None:
    run = run_script("platform", objects=NO_INGRESS, FAKE_CAPABILITY="DELETING")
    assert run.ok, run.output
    assert run.index("patch application platform") < run.index("delete application platform")


@needs_bash
@pytest.mark.parametrize("capability", ["MISSING", "DELETING", "FAILED", "DELETE_FAILED"])
def test_platform_without_the_capability_deletes_the_controller_itself_and_finishes(
    run_script: Any, capability: str
) -> None:
    run = run_script("platform", objects=NO_INGRESS, FAKE_CAPABILITY=capability)
    assert run.ok, run.output
    assert not run.has("argocd", "application", "platform")
    assert not run.has("aws-load-balancer-controller", "deployments", "aws-load-balancer-controller")
    assert run.index("delete application platform") < run.index("delete deployments --all")


@needs_bash
def test_platform_without_the_capability_and_without_the_application_still_removes_the_controller(
    run_script: Any,
) -> None:
    objects = [o for o in NO_INGRESS if o != "argocd application platform"]
    run = run_script("platform", objects=objects, FAKE_CAPABILITY="MISSING", FAKE_NO_CRD="1")
    assert run.ok, run.output
    assert not run.has("aws-load-balancer-controller", "deployments", "aws-load-balancer-controller")


@needs_bash
def test_the_fake_does_not_cascade_when_the_finalizer_was_removed(run_script: Any) -> None:
    # guards the model of the fake: the platform step passes only because the script deletes the Deployment itself
    run = run_script("platform", objects=NO_INGRESS, FAKE_CAPABILITY="MISSING")
    assert run.index("patch application platform") < run.index("delete deployments --all")


@needs_bash
@pytest.mark.parametrize("capability", ["CREATING", "UPDATING"])
def test_a_capability_that_is_still_changing_fails_the_step_without_removing_anything(
    run_script: Any, capability: str
) -> None:
    run = run_script("platform", objects=NO_INGRESS, FAKE_CAPABILITY=capability)
    assert not run.ok and f"the capability is {capability}" in run.output
    assert not [c for c in run.calls if " delete " in c or " patch " in c]


@needs_bash
def test_platform_refuses_to_run_while_an_ingress_exists_in_any_namespace(run_script: Any) -> None:
    run = run_script("platform", objects=[*NO_INGRESS, "other ingresses leftover-123456789012"])
    assert not run.ok and "Ingress objects still exist" in run.output and "ingresses/leftover-<account>" in run.output
    assert "123456789012" not in run.output
    assert not [c for c in run.calls if " delete " in c or " patch " in c]


@needs_bash
@pytest.mark.parametrize("step", STEPS)
def test_every_step_succeeds_on_an_environment_that_never_had_argo_cd(run_script: Any, step: str) -> None:
    run = run_script(step, objects=[], FAKE_NO_CRD="1", FAKE_CAPABILITY="MISSING", FAKE_RELEASES="")
    assert run.ok, run.output
    assert not [c for c in run.calls if " delete " in c and "namespace" not in c]
    assert not [c for c in run.calls if " patch " in c]


# ---------------------------------------------------------------- time limit, failures, input
@needs_bash
def test_a_time_limit_prints_what_is_still_present_redacted_and_fails(run_script: Any) -> None:
    objects = [*FULL_ENVIRONMENT, "calculator deployments web-123456789012"]
    run = run_script(
        "calculator", objects=objects, FAKE_STUCK="deployments/web-123456789012", UNREGISTER_TIMEOUT_SECONDS="0"
    )
    assert not run.ok
    assert "Still present after 0 seconds" in run.result.stderr and "deployments/web-<account>" in run.result.stderr
    assert "123456789012" not in run.output
    assert "did not finish" in run.result.stderr


@needs_bash
def test_a_time_limit_in_the_namespaces_fails_and_names_them(run_script: Any) -> None:
    run = run_script("leftovers", FAKE_STUCK="namespace/calculator", UNREGISTER_TIMEOUT_SECONDS="0")
    assert not run.ok and "namespace/calculator" in run.result.stderr


@needs_bash
def test_an_unreachable_cluster_or_an_unreadable_capability_fails_instead_of_skipping(run_script: Any) -> None:
    down = run_script("calculator", FAKE_DOWN="1")
    assert not down.ok and "the cluster does not answer" in down.output
    denied = run_script("calculator", FAKE_CAPABILITY="DENIED")
    assert not denied.ok and "cannot read the capability" in denied.output and "123456789012" not in denied.output
    assert not [c for c in denied.calls if " delete " in c]
    broken = run_script("root", FAKE_CRD_ERROR="1")
    assert not broken.ok and "cannot read the Argo CD resource definitions" in broken.output


@needs_bash
@pytest.mark.parametrize("step", ["root", "calculator", "platform", "leftovers"])
def test_a_kubectl_error_after_the_first_check_fails_the_step_instead_of_reading_as_nothing_left(
    run_script: Any, step: str
) -> None:
    # the cluster answers the start check and the first reads, then every read fails (a timeout, an expired token)
    objects = NO_INGRESS if step == "platform" else None
    run = run_script(step, objects=objects, FAKE_FAIL_AFTER="3")
    assert not run.ok and "nothing is left" not in run.output
    assert "cannot read the" in run.output


@needs_bash
def test_a_kind_that_the_cluster_does_not_know_reads_as_nothing(run_script: Any) -> None:
    run = run_script("calculator", FAKE_NO_TGB="1")
    assert run.ok, run.output


@needs_bash
def test_the_step_and_the_environment_are_validated(run_script: Any) -> None:
    assert not run_script("everything").ok
    assert "--step must be" in run_script("everything").output
    for name in ("ENV_TYPE", "CLUSTER_NAME", "CONTEXT", "REGION_CODE"):
        run = run_script("root", **{name: None})
        assert not run.ok and f"{name} is required" in run.output
        assert not [c for c in run.calls if c.startswith("kubectl")]
    assert "ENV_TYPE must be" in run_script("root", ENV_TYPE="stage").output
    assert "UNREGISTER_TIMEOUT_SECONDS" in run_script("root", UNREGISTER_TIMEOUT_SECONDS="soon").output


# ---------------------------------------------------------------- static checks
def test_the_namespaces_of_the_script_match_register_order() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    block = re.search(r"\nNAMESPACES=\((.*?)\)\n", text, re.DOTALL)
    assert block is not None
    assert tuple(re.findall(r'"([^"]+)"', block[1])) == NAMESPACES


def test_the_objects_of_the_script_match_the_files_that_register_applies() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    def listed(variable: str) -> list[str]:
        match = re.search(rf"\n{variable}=\((.*?)\)\n", text)
        assert match is not None
        return re.findall(r'"([^"]+)"', match[1])

    def names(relative: str, kind: str) -> list[str]:
        documents = yaml.safe_load_all(re.sub(r"\$\{\w+\}", "x", (GITOPS / relative).read_text(encoding="utf-8")))
        return [d["metadata"]["name"] for d in documents if d and d["kind"] == kind]

    projects = [
        n for f in sorted((GITOPS / "projects").glob("*.yaml")) for n in names(f"projects/{f.name}", "AppProject")
    ]
    assert sorted(listed("APPROJECTS")) == sorted(p for p in projects if p != "default")
    roles = {n for f in ("read", "cluster", "operator") for n in names(f"rbac/{f}.yaml", "ClusterRole")}
    assert set(listed("CLUSTER_ROLES")) == roles
    assert names("cluster/cluster-secret.yaml", "Secret") == ["cluster-x"]
    assert 'remove_if_present secret "cluster-${CLUSTER_NAME}"' in text


def test_the_script_has_no_set_x_and_never_touches_the_configuration_repository_or_the_connection() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"set\s+-[a-z]*x", text)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"connection|CONFIG_REPO|GITHUB_ORGANIZATION|gitops|git clone|ssm|codeconnections", code, re.I)
    for line in code.splitlines():
        if re.search(r"\b(echo|printf|cat|tee)\b|<<", line):
            assert not re.search(r"\$\{?(status|errors|present|left)\b", line) or "emit" in line, line
    assert text.count("emit") >= 5  # every printed state goes through the redaction filter
