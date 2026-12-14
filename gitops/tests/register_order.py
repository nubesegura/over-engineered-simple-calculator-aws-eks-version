"""Apply order of the `register` step (spec 002, I4.4) and the namespaces it creates.

The script of I4.4 imports these constants; `test_register_order.py` proves that the order is the only one in which
every `kubectl apply` can succeed (a Role or RoleBinding fails in a missing namespace, a binding needs its role's
subjects only at use time, the root Application needs the RBAC and the projects already in place).
"""

from __future__ import annotations

# Namespaces created by register, with the Pod Security labels the Applications no longer manage.
NAMESPACES: dict[str, dict[str, str]] = {
    "calculator": {
        "pod-security.kubernetes.io/enforce": "restricted",
        "pod-security.kubernetes.io/audit": "restricted",
        "pod-security.kubernetes.io/warn": "restricted",
    },
    "aws-load-balancer-controller": {
        "pod-security.kubernetes.io/enforce": "baseline",
        "pod-security.kubernetes.io/audit": "restricted",
        "pod-security.kubernetes.io/warn": "restricted",
    },
}

# (step, manifest files under gitops/ that the step applies, in order). The namespaces and the root Application are
# not files of gitops/: register creates the first and renders the second from the root chart.
REGISTER_STEPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("namespaces", ()),
    ("cluster-rbac", ("rbac/read.yaml", "rbac/cluster.yaml", "rbac/operator.yaml")),
    ("namespaced-rbac", ("rbac/calculator.yaml", "rbac/platform.yaml")),
    ("cluster-secret", ("cluster/cluster-secret.yaml",)),
    (
        "app-projects",
        (
            "projects/default.yaml",
            "projects/root.yaml",
            "projects/calculator.yaml",
            "projects/platform.yaml",
        ),
    ),
    ("notifications", ("notifications/argocd-notifications-cm.yaml",)),
    ("root-application", ()),
)
