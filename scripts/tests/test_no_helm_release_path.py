"""The calculator and the controller are deployed by Argo CD only (spec 002, I5.2, requirements 8.5, 8.7, 14.1).

Fails on any `helm upgrade`, `helm install`, `helm uninstall` or `kubectl apply` of a release in the scripts, the
workflows and the buildspec, except the Cluster Autoscaler lines of helm_addons.sh and its uninstall step. The files
of the old release path no longer exist.
"""

from __future__ import annotations

import re
from pathlib import Path

from conftest import REPO

WRITE_COMMANDS = re.compile(r"\b(helm\s+(upgrade|install|uninstall)|kubectl\s+(--\S+\s+\S+\s+)*apply)\b")
ALLOWED = {
    "scripts/helm_addons.sh": 'helm upgrade --install "$CA_CHART_NAME"',
    "scripts/argocd_unregister.sh": 'helm uninstall "$AUTOSCALER_RELEASE"',
    # the registration applies only the files it rendered into its temporary folder (namespaces, RBAC, projects, the
    # root Application), never a release
    "scripts/argocd_register.sh": 'kubectl apply -f "$1" 2>&1 | emit',
}


def scanned() -> list[Path]:
    found = [*(REPO / "scripts").glob("*.sh"), *(REPO / "scripts").glob("*.py"), REPO / "scripts" / "buildspec.yml"]
    found += list((REPO / ".github" / "workflows").glob("*.yml"))
    for folder in ("gitops", "chart-addons"):
        found += [
            path
            for path in (REPO / folder).rglob("*")
            if path.is_file() and path.suffix in {".sh", ".py", ".yml", ".yaml", ".tpl"} and "tests" not in path.parts
        ]
    return sorted(found)


def test_only_the_autoscaler_lines_and_the_registration_write_to_the_cluster() -> None:
    offenders: list[str] = []
    for path in scanned():
        relative = path.relative_to(REPO).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            code = line.split("#", 1)[0] if line.lstrip().startswith("#") else line
            if WRITE_COMMANDS.search(code) and ALLOWED.get(relative, "\0") not in line:
                offenders.append(f"{relative}:{number}")
    assert offenders == []


def test_the_registration_applies_only_its_rendered_files() -> None:
    text = (REPO / "scripts" / "argocd_register.sh").read_text(encoding="utf-8")
    assert text.count("kubectl apply") == 1
    assert 'apply_file "$file"' in text and 'apply_file "$rendered"' in text


def test_the_autoscaler_is_the_only_release_name_in_the_allowed_lines() -> None:
    addons = (REPO / "scripts" / "helm_addons.sh").read_text(encoding="utf-8")
    assert addons.count("helm upgrade --install") == 1 and "CA_CHART_NAME" in addons
    unregister = (REPO / "scripts" / "argocd_unregister.sh").read_text(encoding="utf-8")
    assert 'AUTOSCALER_RELEASE="cluster-autoscaler"' in unregister and unregister.count("helm uninstall") == 1


def test_the_old_release_path_files_are_gone() -> None:
    assert not (REPO / "scripts" / "helm_deploy.sh").exists()
    assert not (REPO / "scripts" / "tests" / "test_helm_deploy.py").exists()
    assert not (REPO / "scripts" / "helm_uninstall.sh").exists()  # folded into argocd_unregister.sh (spec 002, I6.1)


def test_the_scanner_would_catch_a_release_command() -> None:
    for line in (
        "helm upgrade --install calculator chart/",
        "  helm install x y",
        "helm uninstall calculator",
        "kubectl apply -f x.yaml",
    ):
        assert WRITE_COMMANDS.search(line)
    assert not WRITE_COMMANDS.search("helm list --short")
