"""AppProject manifests (spec 002, I3.1): limits of the four projects, rendered for both environments."""

from __future__ import annotations

import copy
import re
from typing import Any

import pytest
from support import (
    ACCOUNT_LIKE,
    ENVS,
    GITOPS,
    PLACEHOLDER_ACCOUNT,
    REPO,
    committed_files,
    has_wildcard,
    render_file,
)

PROJECTS = ("root", "calculator", "platform", "default")
EKS_CHARTS = "https://aws.github.io/eks-charts"
CONTROLLER_NAMESPACE = "aws-load-balancer-controller"
PLATFORM_CLUSTER_KINDS = {
    "ClusterRole",
    "ClusterRoleBinding",
    "CustomResourceDefinition",
    "IngressClass",
    "IngressClassParams",
    "MutatingWebhookConfiguration",
    "ValidatingWebhookConfiguration",
}
Spec = dict[str, Any]


def project(name: str, env: str) -> Spec:
    (doc,) = render_file(f"projects/{name}.yaml", env)
    assert doc["kind"] == "AppProject"
    assert doc["metadata"] == {"name": name, "namespace": "argocd"}
    spec: Spec = doc["spec"]
    return spec


def kinds(entries: list[dict[str, str]]) -> set[str]:
    return {entry["kind"] for entry in entries}


def check_limits(name: str, spec: Spec, env: str) -> None:
    """The limits of one project; also run on mutated copies to prove that it detects a loosened project."""
    cluster = f"eksc-useast2-oecalc-{env}"
    assert not has_wildcard(spec), f"{name}: wildcard"
    assert "cluster-autoscaler" not in repr(spec).lower()
    assert all(d.get("name") == cluster and "server" not in d for d in spec["destinations"]), f"{name}: destination"
    this_repo = [r for r in spec["sourceRepos"] if r != EKS_CHARTS and "config" not in r]
    if name == "root":
        assert len(spec["sourceRepos"]) == 2 and any("config" in r for r in spec["sourceRepos"])
        assert [d["namespace"] for d in spec["destinations"]] == ["argocd"]
        assert spec["clusterResourceWhitelist"] == []
        assert spec["namespaceResourceWhitelist"] == [{"group": "argoproj.io", "kind": "Application"}]
    elif name == "calculator":
        assert len(spec["sourceRepos"]) == 1 and len(this_repo) == 1
        assert [d["namespace"] for d in spec["destinations"]] == ["calculator"]
        assert spec["clusterResourceWhitelist"] == []
    elif name == "platform":
        assert sorted(spec["sourceRepos"]) == sorted([EKS_CHARTS, *this_repo]) and len(this_repo) == 1
        assert [d["namespace"] for d in spec["destinations"]] == [CONTROLLER_NAMESPACE]
        assert kinds(spec["clusterResourceWhitelist"]) == PLATFORM_CLUSTER_KINDS
    else:
        assert spec["sourceRepos"] == [] and spec["destinations"] == []
        assert spec["clusterResourceWhitelist"] == [] and spec["namespaceResourceWhitelist"] == []


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("name", PROJECTS)
def test_project_limits(name: str, env: str) -> None:
    check_limits(name, project(name, env), env)


def test_only_the_four_projects_exist() -> None:
    assert sorted(p.stem for p in (GITOPS / "projects").glob("*.yaml")) == sorted(PROJECTS)


@pytest.mark.parametrize("env", ENVS)
def test_calculator_kinds_are_the_kinds_the_chart_renders(env: str) -> None:
    chart_kinds = set()
    for template in (REPO / "chart" / "templates").glob("*.yaml"):
        chart_kinds |= set(re.findall(r"^kind: (\w+)$", template.read_text(encoding="utf-8"), re.MULTILINE))
    allowed = kinds(project("calculator", env)["namespaceResourceWhitelist"])
    assert allowed == chart_kinds - {"Namespace"}


@pytest.mark.parametrize("env", ENVS)
def test_platform_namespaced_kinds_are_the_design_list(env: str) -> None:
    allowed = kinds(project("platform", env)["namespaceResourceWhitelist"])
    assert allowed == {
        "Deployment",
        "ServiceAccount",
        "Service",
        "Secret",
        "Role",
        "RoleBinding",
        "PodDisruptionBudget",
    }


def test_the_future_autoscaler_comment_exists_without_the_current_one() -> None:
    text = (GITOPS / "projects" / "platform.yaml").read_text(encoding="utf-8")
    assert "future node autoscaler" in text and "spec 003" in text
    assert "cluster-autoscaler" not in text.lower() and "cluster autoscaler" not in text.lower()


def test_destinations_never_name_a_cluster_url() -> None:
    for name in PROJECTS:
        text = (GITOPS / "projects" / f"{name}.yaml").read_text(encoding="utf-8")
        assert "server:" not in text


# ---------------------------------------------------------------- the checks fail on a loosened project


def mutations(name: str, spec: Spec) -> list[tuple[str, Spec]]:
    def mutated(change: Any) -> Spec:
        copy_ = copy.deepcopy(spec)
        change(copy_)
        return copy_

    result: list[tuple[str, Spec]] = [
        (
            "extra namespace",
            mutated(
                lambda s: s["destinations"].append(
                    {
                        "name": s["destinations"][0]["name"] if s["destinations"] else "x",
                        "namespace": "kube-system",
                    }
                )
            ),
        ),
        (
            "extra repository",
            mutated(lambda s: s["sourceRepos"].append("https://example.invalid/other.git")),
        ),
        ("wildcard source", mutated(lambda s: s["sourceRepos"].append("*"))),
        (
            "wildcard kind",
            mutated(lambda s: s["namespaceResourceWhitelist"].append({"group": "*", "kind": "*"})),
        ),
        (
            "cluster kind",
            mutated(
                lambda s: s["clusterResourceWhitelist"].append(
                    {"group": "rbac.authorization.k8s.io", "kind": "ClusterRole"}
                )
            ),
        ),
        (
            "cluster url",
            mutated(lambda s: s["destinations"].append({"server": "https://kubernetes.default.svc", "namespace": "x"})),
        ),
    ]
    return result


@pytest.mark.parametrize("name", PROJECTS)
def test_the_checks_fail_on_a_loosened_project(name: str) -> None:
    spec = project(name, "dev")
    for label, loosened in mutations(name, spec):
        if name == "platform" and label == "cluster kind":
            continue  # ClusterRole is already allowed in platform; the next test covers a new kind there
        with pytest.raises(AssertionError):
            check_limits(name, loosened, "dev")
        assert label


def test_the_checks_fail_on_a_new_cluster_kind_in_platform() -> None:
    spec = project("platform", "dev")
    spec["clusterResourceWhitelist"].append({"group": "", "kind": "Namespace"})
    with pytest.raises(AssertionError):
        check_limits("platform", spec, "dev")


# ---------------------------------------------------------------- nothing real in the committed files


def test_no_account_like_number_in_committed_files() -> None:
    for path in committed_files():
        text = path.read_text(encoding="utf-8")
        for number in ACCOUNT_LIKE.findall(text):
            assert number == PLACEHOLDER_ACCOUNT, f"{path.relative_to(GITOPS)}"
