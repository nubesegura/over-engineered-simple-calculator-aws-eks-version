"""The apply order of register (spec 002, I4.4, review finding M4)."""

from __future__ import annotations

from pathlib import Path

import yaml
from register_order import NAMESPACES, REGISTER_STEPS
from support import GITOPS, render_file

STEPS = [name for name, _ in REGISTER_STEPS]
KINDS_OF_STEP = {
    "cluster-rbac": {"ClusterRole", "ClusterRoleBinding"},
    "namespaced-rbac": {"Role", "RoleBinding"},
    "cluster-secret": {"Secret"},
    "app-projects": {"AppProject"},
    "notifications": {"ConfigMap"},
}


def test_the_steps_are_in_the_documented_order() -> None:
    assert STEPS == [
        "namespaces",
        "cluster-rbac",
        "namespaced-rbac",
        "cluster-secret",
        "app-projects",
        "notifications",
        "root-application",
    ]


def test_every_step_applies_only_its_kinds() -> None:
    for step, files in REGISTER_STEPS:
        for relative in files:
            kinds = {doc["kind"] for doc in render_file(relative, "dev")}
            assert kinds <= KINDS_OF_STEP[step], f"{relative} in step {step}: {kinds}"


def test_every_namespace_of_the_rbac_is_created_before_the_rbac_is_applied() -> None:
    assert STEPS.index("namespaces") < STEPS.index("namespaced-rbac")
    for relative in dict(REGISTER_STEPS)["namespaced-rbac"]:
        for doc in render_file(relative, "dev"):
            assert doc["metadata"]["namespace"] in NAMESPACES, relative


def test_the_rbac_and_the_projects_precede_the_root_application() -> None:
    root = STEPS.index("root-application")
    assert root == len(STEPS) - 1
    for step in ("cluster-rbac", "namespaced-rbac", "app-projects", "notifications"):
        assert STEPS.index(step) < root


def test_the_steps_list_every_manifest_of_gitops_exactly_once() -> None:
    listed = [relative for _, files in REGISTER_STEPS for relative in files]
    assert len(listed) == len(set(listed))
    on_disk = {
        str(path.relative_to(GITOPS))
        for folder in ("rbac", "projects", "cluster", "notifications")
        for path in (GITOPS / folder).glob("*.yaml")
    }
    assert set(listed) == on_disk


def test_the_namespaces_match_the_destinations_of_the_applications() -> None:
    projects = {Path(f).stem: render_file(f, "dev")[0] for f in ("projects/calculator.yaml", "projects/platform.yaml")}
    destinations = {d["namespace"] for p in projects.values() for d in p["spec"]["destinations"]}
    assert destinations == set(NAMESPACES)
    assert yaml.safe_dump(NAMESPACES)  # plain data the script can serialize


def test_the_namespaces_carry_the_pod_security_labels_the_applications_no_longer_manage() -> None:
    calculator = NAMESPACES["calculator"]
    controller = NAMESPACES["aws-load-balancer-controller"]
    assert set(calculator.values()) == {"restricted"}
    assert controller["pod-security.kubernetes.io/enforce"] == "baseline"
    assert (
        controller["pod-security.kubernetes.io/audit"] == controller["pod-security.kubernetes.io/warn"] == "restricted"
    )
