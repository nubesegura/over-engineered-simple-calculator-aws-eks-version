"""Shared canvas of the architecture page: zones and the slots where a scene may place its nodes.

Every scene draws its own nodes (ids carry a scene prefix), but all scenes share these zones, so a node is always
drawn inside the boundary it really lives in. A zone is shown only while one of its nodes is visible.
"""

from typing import Any

SIZE = [1400, 820]
NODE = [170, 56]

ZONES: list[dict[str, Any]] = [
    {"id": "out", "x": 10, "y": 10, "w": 166, "h": 800, "label": "Internet and GitHub"},
    {"id": "other", "x": 184, "y": 10, "w": 164, "h": 800, "label": "Other repositories", "inner": True},
    {
        "id": "aws",
        "x": 356,
        "y": 10,
        "w": 1034,
        "h": 800,
        "label": "AWS account of the environment, Region us-east-2",
        "icon": "region",
    },
    {
        "id": "vpc",
        "x": 368,
        "y": 44,
        "w": 782,
        "h": 600,
        "label": "VPC",
        "icon": "virtual-private-cloud-vpc",
        "inner": True,
    },
    {"id": "eks", "x": 548, "y": 112, "w": 418, "h": 524, "label": "EKS cluster", "inner": True},
    {"id": "ns", "x": 748, "y": 214, "w": 210, "h": 416, "label": "Namespace calculator", "inner": True},
]


def _slot(x: int, y: int, w: int) -> dict[str, int]:
    return {"x": x, "y": y, "w": w}


def OUT(y: int) -> dict[str, int]:  # noqa: N802 - slot helpers read like coordinates in the scene files
    """Left column: browser, owner, GitHub."""
    return _slot(16, y, 158)


def OTH(y: int, w: int = 152) -> dict[str, int]:  # noqa: N802
    """Resources of other repositories (grey dashed zone)."""
    return _slot(190, y, w)


def A(y: int) -> dict[str, int]:  # noqa: N802
    """VPC, left of the cluster: load balancer, CodeBuild, bastion."""
    return _slot(378, y, 160)


def EL(y: int) -> dict[str, int]:  # noqa: N802
    """Inside the cluster, outside the namespace (control plane objects, kube-system, node agents)."""
    return _slot(562, y, 176)


def ET() -> dict[str, int]:  # noqa: N802
    """Inside the cluster, above the namespace."""
    return _slot(758, 146, 192)


def NS(row: int) -> dict[str, int]:  # noqa: N802
    """Inside the namespace calculator, rows 0 to 4."""
    return _slot(758, 250 + 72 * row, 192)


def D(y: int) -> dict[str, int]:  # noqa: N802
    """VPC, right of the cluster: RDS Proxy and the database (private subnets)."""
    return _slot(978, y, 162)


def R(y: int) -> dict[str, int]:  # noqa: N802
    """Regional services, outside the VPC (right column)."""
    return _slot(1162, y, 190)


def B(col: int, row: int) -> dict[str, int]:  # noqa: N802
    """Regional services, outside the VPC (bottom band), 6 columns and 2 rows."""
    return _slot(368 + 170 * col, 656 + 76 * row, 164)
