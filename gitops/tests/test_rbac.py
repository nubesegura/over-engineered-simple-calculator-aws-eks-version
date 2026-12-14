"""Deployment RBAC (spec 002, I3.3): the rules are diffed against row 62 of docs/architecture.md."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from support import (
    ENVS,
    GITOPS,
    fictitious_values,
    has_wildcard,
    render_file,
    render_text,
)

RBAC_FILES = ("read", "calculator", "platform", "cluster")
NAMESPACES = ("calculator", "aws-load-balancer-controller")
ROLE_NAMES = (
    "oecalc-argocd-read",
    "oecalc-argocd-calculator",
    "oecalc-argocd-platform",
    "oecalc-argocd-cluster",
)
READ = ("get", "list", "watch")
WRITE = (*READ, "create", "update", "patch", "delete")
CHANGE = ("update", "patch", "delete")
RBAC_API = "rbac.authorization.k8s.io"

# Names that the controller chart renders (the release sets fullnameOverride to this name) and the operator RBAC
CONTROLLER = "aws-load-balancer-controller"
CONTROLLER_CLUSTER_ROLE = f"{CONTROLLER}-role"
CONTROLLER_CLUSTER_ROLE_BINDING = f"{CONTROLLER}-rolebinding"
CONTROLLER_WEBHOOK = "aws-load-balancer-webhook"
OPERATOR_OBJECT = "calc-operator-nodes-readonly"
CONTROLLER_CRDS = (
    "ingressclassparams.elbv2.k8s.aws",
    "targetgroupbindings.elbv2.k8s.aws",
)
INGRESS_CLASS = "alb"

Rule = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]  # groups, resources, verbs, names


def rule(
    groups: tuple[str, ...],
    resources: tuple[str, ...],
    verbs: tuple[str, ...],
    names: tuple[str, ...] = (),
) -> Rule:
    return (
        groups,
        tuple(sorted(resources)),
        tuple(sorted(verbs)),
        tuple(sorted(names)),
    )


# Row 62, read: "get, list, watch on the managed kinds and their children"; no Secret.
READ_RESOURCES: dict[str, tuple[str, ...]] = {
    "": (
        "pods",
        "services",
        "serviceaccounts",
        "endpoints",
        "namespaces",
        "limitranges",
        "resourcequotas",
    ),
    "apps": ("deployments", "replicasets"),
    "batch": ("jobs",),
    "policy": ("poddisruptionbudgets",),
    "autoscaling": ("horizontalpodautoscalers",),
    "networking.k8s.io": ("ingresses", "networkpolicies", "ingressclasses"),
    "discovery.k8s.io": ("endpointslices",),
    RBAC_API: ("roles", "rolebindings", "clusterroles", "clusterrolebindings"),
    "apiextensions.k8s.io": ("customresourcedefinitions",),
    "admissionregistration.k8s.io": (
        "mutatingwebhookconfigurations",
        "validatingwebhookconfigurations",
    ),
    "elbv2.k8s.aws": ("ingressclassparams", "targetgroupbindings"),
}

# Row 62 as amended by the owner (2026-11-30, review I3A M1): write only on what each chart renders.
# platform: Deployment, ServiceAccount, Service, Secret (webhook TLS), Role and RoleBinding (leader election), PDB.
PLATFORM_WRITE: dict[str, tuple[str, ...]] = {
    "apps": ("deployments",),
    "": ("serviceaccounts", "services", "secrets"),
    RBAC_API: ("roles", "rolebindings"),
    "policy": ("poddisruptionbudgets",),
}
# Without "bind" and "escalate", the platform identity may create the leader-election Role only if it holds what that
# Role grants: configmaps, leases and events in the namespace.
LEADER_ELECTION: set[Rule] = {
    rule(("",), ("configmaps",), ("create", "get", "patch", "update")),
    rule(("coordination.k8s.io",), ("leases",), ("create", "get", "patch", "update")),
    rule(("",), ("events",), ("create", "patch")),
}
# calculator: the kinds of chart/templates (HPA, Ingress, Job, NetworkPolicy, LimitRange, ResourceQuota are chart
# kinds that row 62 lacks). No Secret write, no Role or RoleBinding: the chart renders none; Secret is read only.
CALCULATOR_WRITE: dict[str, tuple[str, ...]] = {
    "apps": ("deployments",),
    "": ("serviceaccounts", "services", "limitranges", "resourcequotas"),
    "policy": ("poddisruptionbudgets",),
    "autoscaling": ("horizontalpodautoscalers",),
    "batch": ("jobs",),
    "networking.k8s.io": ("ingresses", "networkpolicies"),
}


def write_rules(kinds: dict[str, tuple[str, ...]]) -> set[Rule]:
    return {rule((group,), resources, WRITE) for group, resources in kinds.items()}


# Row 62, cluster-wide: create cannot be limited by name (and a PATCH can create too); everything else only by the
# controller and operator names. "bind" is by name; there is no "escalate" anywhere.
CREATE_ONLY: dict[str, tuple[str, ...]] = {
    RBAC_API: ("clusterroles", "clusterrolebindings"),
    "apiextensions.k8s.io": ("customresourcedefinitions",),
    "networking.k8s.io": ("ingressclasses",),
    "elbv2.k8s.aws": ("ingressclassparams",),
    "admissionregistration.k8s.io": (
        "mutatingwebhookconfigurations",
        "validatingwebhookconfigurations",
    ),
}
# These are the only cluster-wide writes without resourceNames besides create: without "escalate", Kubernetes accepts
# the controller ClusterRole only if the writer holds every one of its rules cluster-wide (owner decision M2).
# Held so that the ClusterRoles can be created and updated without "escalate": the rules of the controller ClusterRole
# (chart 3.6.0) and of calc-operator-nodes-readonly (chart-addons/operator-rbac.yaml). Refresh on a version bump.
HELD_FOR_CLUSTER_ROLES: set[Rule] = {
    rule(("elbv2.k8s.aws",), ("targetgroupbindings",), WRITE),
    rule(("elbv2.k8s.aws",), ("ingressclassparams",), READ),
    rule(("elbv2.k8s.aws",), ("targetgroupbindings/status",), ("update", "patch")),
    rule(("",), ("events",), ("create", "patch")),
    rule(("",), ("namespaces", "nodes", "pods"), READ),
    rule(("",), ("services",), (*READ, "update", "patch")),
    rule(("discovery.k8s.io",), ("endpointslices",), READ),
    rule(("networking.k8s.io",), ("ingressclasses",), READ),
    rule(("networking.k8s.io",), ("ingresses",), (*READ, "update", "patch")),
    rule(("networking.k8s.io",), ("ingresses/status",), ("get", "update", "patch")),
    rule(("metrics.k8s.io",), ("nodes", "pods"), ("get", "list")),
}
CLUSTER_RULES: set[Rule] = {
    *(rule((group,), resources, ("create",)) for group, resources in CREATE_ONLY.items()),
    rule(
        (RBAC_API,),
        ("clusterroles",),
        (*CHANGE, "bind"),
        (CONTROLLER_CLUSTER_ROLE, OPERATOR_OBJECT),
    ),
    rule(
        (RBAC_API,),
        ("clusterrolebindings",),
        CHANGE,
        (CONTROLLER_CLUSTER_ROLE_BINDING, OPERATOR_OBJECT),
    ),
    rule(
        ("apiextensions.k8s.io",),
        ("customresourcedefinitions",),
        CHANGE,
        CONTROLLER_CRDS,
    ),
    rule(("networking.k8s.io",), ("ingressclasses",), CHANGE, (INGRESS_CLASS,)),
    rule(("elbv2.k8s.aws",), ("ingressclassparams",), CHANGE, (INGRESS_CLASS,)),
    rule(
        ("admissionregistration.k8s.io",),
        ("mutatingwebhookconfigurations", "validatingwebhookconfigurations"),
        CHANGE,
        (CONTROLLER_WEBHOOK,),
    ),
    *HELD_FOR_CLUSTER_ROLES,
}
EXPECTED: dict[str, set[Rule]] = {
    "oecalc-argocd-read": {rule((group,), resources, READ) for group, resources in READ_RESOURCES.items()},
    "oecalc-argocd-calculator": {
        *write_rules(CALCULATOR_WRITE),
        rule(("",), ("secrets",), READ),
    },
    "oecalc-argocd-platform": {*write_rules(PLATFORM_WRITE), *LEADER_ELECTION},
    "oecalc-argocd-cluster": CLUSTER_RULES,
}
KIND_OF = {
    "oecalc-argocd-read": "ClusterRole",
    "oecalc-argocd-calculator": "Role",
    "oecalc-argocd-platform": "Role",
    "oecalc-argocd-cluster": "ClusterRole",
}
NAMESPACE_OF = {
    "oecalc-argocd-calculator": "calculator",
    "oecalc-argocd-platform": "aws-load-balancer-controller",
}

Doc = dict[str, Any]


def all_docs(env: str) -> list[Doc]:
    return [doc for name in RBAC_FILES for doc in render_file(f"rbac/{name}.yaml", env)]


def normalized(doc: Doc) -> set[Rule]:
    return {
        rule(
            tuple(r["apiGroups"]),
            tuple(r["resources"]),
            tuple(r["verbs"]),
            tuple(r.get("resourceNames", ())),
        )
        for r in doc["rules"]
    }


def check_safety(docs: list[Doc]) -> None:
    """Row 62 limits that must hold whatever the rule list looks like; also run on mutated copies."""
    for doc in docs:
        assert not has_wildcard(doc), doc["metadata"]["name"]
        assert doc["metadata"].get("namespace") != "kube-system"
        if doc["kind"] == "RoleBinding":
            assert doc["metadata"]["namespace"] in NAMESPACES
        for r in doc.get("rules", []):
            # Only proves that no rule NAMES kube-system; the accepted unnamed rules also reach it (see
            # test_cluster_wide_unnamed_writes_are_exactly_the_accepted_set).
            assert "kube-system" not in repr(r)
            assert "escalate" not in r["verbs"], "escalate is never granted"
            assert "bind" not in r["verbs"] or r.get("resourceNames"), "bind without resourceNames"
            if "secrets" in r["resources"]:
                assert doc["kind"] == "Role" and doc["metadata"]["namespace"] in NAMESPACES, (
                    "Secret outside the two namespaces"
                )
                if doc["metadata"]["name"] == "oecalc-argocd-calculator":
                    assert set(r["verbs"]) <= set(READ), "Secret write in calculator"
            if doc["kind"] == "ClusterRole" and set(r["verbs"]) - set(READ):
                is_create_only = r["verbs"] == ["create"]
                is_held = (
                    rule(tuple(r["apiGroups"]), tuple(r["resources"]), tuple(r["verbs"])) in HELD_FOR_CLUSTER_ROLES
                )
                assert r.get("resourceNames") or is_create_only or is_held, (
                    f"cluster-wide write without resourceNames: {r}"
                )


@pytest.mark.parametrize("env", ENVS)
def test_rules_equal_row_62(env: str) -> None:
    docs = {d["metadata"]["name"]: d for d in all_docs(env) if d["kind"] in ("ClusterRole", "Role")}
    assert set(docs) == set(ROLE_NAMES)
    for name, doc in docs.items():
        assert doc["kind"] == KIND_OF[name]
        assert doc["metadata"].get("namespace") == NAMESPACE_OF.get(name)
        assert normalized(doc) == EXPECTED[name], name


@pytest.mark.parametrize("env", ENVS)
def test_safety_limits(env: str) -> None:
    check_safety(all_docs(env))


@pytest.mark.parametrize("env", ENVS)
def test_cluster_wide_unnamed_writes_are_exactly_the_accepted_set(env: str) -> None:
    """These rules (G23) hold no resourceNames, so they also reach kube-system; nothing else may join them."""
    cluster = next(d for d in all_docs(env) if d["metadata"]["name"] == "oecalc-argocd-cluster")
    unnamed_writes = {
        rule(tuple(r["apiGroups"]), tuple(r["resources"]), tuple(r["verbs"]))
        for r in cluster["rules"]
        if set(r["verbs"]) - set(READ) and not r.get("resourceNames")
    }
    create_only = {rule((group,), resources, ("create",)) for group, resources in CREATE_ONLY.items()}
    held_writes = {r for r in HELD_FOR_CLUSTER_ROLES if set(r[2]) - set(READ)}
    assert unnamed_writes == create_only | held_writes


@pytest.mark.parametrize("env", ENVS)
def test_bindings_bind_each_role_to_the_capability_group(env: str) -> None:
    bindings = [d for d in all_docs(env) if d["kind"] in ("ClusterRoleBinding", "RoleBinding")]
    assert sorted(b["metadata"]["name"] for b in bindings) == sorted(ROLE_NAMES)
    group = f"eks-access-entry:{fictitious_values(env)['CAPABILITY_ROLE_ARN']}"
    for binding in bindings:
        name = binding["metadata"]["name"]
        assert binding["roleRef"] == {
            "apiGroup": RBAC_API,
            "kind": KIND_OF[name],
            "name": name,
        }
        assert binding["kind"] == ("RoleBinding" if name in NAMESPACE_OF else "ClusterRoleBinding")
        assert binding["metadata"].get("namespace") == NAMESPACE_OF.get(name)
        assert binding["subjects"] == [{"apiGroup": RBAC_API, "kind": "Group", "name": group}]


def test_the_subject_group_comes_from_a_placeholder() -> None:
    for name in RBAC_FILES:
        text = (GITOPS / "rbac" / f"{name}.yaml").read_text(encoding="utf-8")
        assert "arn:" not in text
        assert "eks-access-entry:${CAPABILITY_ROLE_ARN}" in text


def test_a_missing_placeholder_value_fails_the_render() -> None:
    text = (GITOPS / "rbac" / "read.yaml").read_text(encoding="utf-8")
    with pytest.raises(KeyError):
        render_text(text + "\n# ${NOT_PROVIDED}\n", "dev")


# ---------------------------------------------------------------- the checks fail on a loosened rule set


def with_rule(docs: list[Doc], role: str, extra: dict[str, Any]) -> list[Doc]:
    changed = copy.deepcopy(docs)
    for doc in changed:
        if doc["metadata"]["name"] == role and doc["kind"] in ("Role", "ClusterRole"):
            doc["rules"].append(extra)
    return changed


@pytest.mark.parametrize(
    "role, extra",
    [
        (
            "oecalc-argocd-cluster",
            {
                "apiGroups": ["rbac.authorization.k8s.io"],
                "resources": ["clusterroles"],
                "verbs": ["delete"],
            },
        ),
        (
            "oecalc-argocd-read",
            {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]},
        ),
        (
            "oecalc-argocd-calculator",
            {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        ),
        (
            "oecalc-argocd-platform",
            {
                "apiGroups": ["rbac.authorization.k8s.io"],
                "resources": ["roles"],
                "verbs": ["escalate"],
            },
        ),
        (
            "oecalc-argocd-cluster",
            {
                "apiGroups": ["rbac.authorization.k8s.io"],
                "resources": ["clusterroles"],
                "verbs": ["bind"],
            },
        ),
        (
            "oecalc-argocd-cluster",
            {
                "apiGroups": ["rbac.authorization.k8s.io"],
                "resources": ["clusterroles"],
                "verbs": ["escalate"],
                "resourceNames": ["aws-load-balancer-controller-role"],
            },
        ),
        (
            "oecalc-argocd-calculator",
            {"apiGroups": ["*"], "resources": ["pods"], "verbs": ["get"]},
        ),
        (
            "oecalc-argocd-platform",
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["*"]},
        ),
        (
            "oecalc-argocd-platform",
            {
                "apiGroups": ["apps"],
                "resources": ["deployments"],
                "verbs": ["get"],
                "resourceNames": ["x"],
                "namespaces": ["kube-system"],
            },
        ),
    ],
)
def test_the_safety_checks_fail_on_a_loosened_rule(role: str, extra: dict[str, Any]) -> None:
    with pytest.raises(AssertionError):
        check_safety(with_rule(all_docs("dev"), role, extra))


def test_the_diff_fails_on_an_extra_rule() -> None:
    docs = with_rule(
        all_docs("dev"),
        "oecalc-argocd-calculator",
        {"apiGroups": ["apps"], "resources": ["statefulsets"], "verbs": ["get"]},
    )
    (role,) = [d for d in docs if d["metadata"]["name"] == "oecalc-argocd-calculator" and d["kind"] == "Role"]
    assert normalized(role) != EXPECTED["oecalc-argocd-calculator"]


# ---------------------------------------------------------------- cluster Secret


@pytest.mark.parametrize("env", ENVS)
def test_cluster_secret_registers_the_cluster_by_its_arn_placeholder(env: str) -> None:
    (secret,) = render_file("cluster/cluster-secret.yaml", env)
    values = fictitious_values(env)
    assert secret["kind"] == "Secret"
    assert secret["metadata"]["namespace"] == "argocd"
    assert secret["metadata"]["labels"] == {"argocd.argoproj.io/secret-type": "cluster"}
    assert secret["stringData"] == {
        "name": values["CLUSTER_NAME"],
        "server": values["CLUSTER_ARN"],
    }
    assert set(secret) == {"apiVersion", "kind", "metadata", "stringData"}


def test_cluster_secret_file_has_no_literal_arn() -> None:
    text = (GITOPS / "cluster" / "cluster-secret.yaml").read_text(encoding="utf-8")
    assert "arn:" not in text
    assert "${CLUSTER_ARN}" in text and "${CLUSTER_NAME}" in text


def test_the_calculator_role_has_no_role_or_secret_write_and_the_platform_role_no_bind() -> None:
    docs = {d["metadata"]["name"]: d for d in all_docs("dev") if d["kind"] == "Role"}
    for r in docs["oecalc-argocd-calculator"]["rules"]:
        assert RBAC_API not in r["apiGroups"], "calculator writes roles"
        assert "bind" not in r["verbs"]
    for r in docs["oecalc-argocd-platform"]["rules"]:
        assert not {"bind", "escalate"} & set(r["verbs"])


def test_the_platform_role_holds_what_the_leader_election_role_grants() -> None:
    (role,) = [d for d in all_docs("dev") if d["metadata"]["name"] == "oecalc-argocd-platform" and d["kind"] == "Role"]
    assert normalized(role) >= LEADER_ELECTION


def test_the_cluster_role_holds_the_rules_of_the_two_clusterroles_it_may_write() -> None:
    (role,) = [
        d for d in all_docs("dev") if d["metadata"]["name"] == "oecalc-argocd-cluster" and d["kind"] == "ClusterRole"
    ]
    operator = [d for d in render_file("../chart-addons/operator-rbac.yaml", "dev") if d["kind"] == "ClusterRole"]
    held = normalized(role)
    for doc in operator:
        for r in doc["rules"]:
            verbs, resources = set(r["verbs"]), set(r["resources"])
            assert any(
                set(h[0]) == set(r["apiGroups"]) and resources <= set(h[1]) and verbs <= set(h[2]) for h in held
            ), r


# ---------------------------------------------------------------- bastion read access to the Applications (QG-B5)
OPERATOR_GROUP = "calc-operator-readonly"
OPERATOR_READ_ROLE = "oecalc-operator-argocd-read"


def test_the_operator_role_reads_only_applications_and_appprojects() -> None:
    for env in ENVS:
        docs = render_file("rbac/operator.yaml", env)
        role = next(d for d in docs if d["kind"] == "ClusterRole")
        assert role["metadata"]["name"] == OPERATOR_READ_ROLE
        assert normalized(role) == {rule(("argoproj.io",), ("applications", "appprojects"), READ)}
        assert not has_wildcard(docs)
        assert "secrets" not in str(role)


def test_the_operator_role_is_bound_only_to_the_bastion_group() -> None:
    docs = render_file("rbac/operator.yaml", "dev")
    binding = next(d for d in docs if d["kind"] == "ClusterRoleBinding")
    assert binding["roleRef"]["name"] == OPERATOR_READ_ROLE and binding["roleRef"]["kind"] == "ClusterRole"
    assert binding["subjects"] == [{"apiGroup": RBAC_API, "kind": "Group", "name": OPERATOR_GROUP}]
    assert {d["kind"] for d in docs} == {"ClusterRole", "ClusterRoleBinding"}


def test_the_operator_group_is_the_one_of_the_bastion_template() -> None:
    template = (GITOPS.parent / "templates" / "bastion.yaml").read_text(encoding="utf-8")
    assert OPERATOR_GROUP in template
