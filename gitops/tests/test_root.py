"""Root chart and the calculator and platform Applications (spec 002, I3.2): rendered with helm, no cluster."""

from __future__ import annotations

import re
import subprocess
from typing import Any

import pytest
import yaml
from support import (
    ENVS,
    FIXTURES,
    HELM_MISSING,
    REPO,
    ROOT_CHART,
    WAF_ARN,
    Doc,
    fictitious_values,
    find_helm,
    manifest_files,
    render_root,
    root_args,
    run_helm,
    stack_values,
)

pytestmark = pytest.mark.skipif(find_helm() is None, reason=HELM_MISSING)

CONTROLLER = "aws-load-balancer-controller"
EKS_CHARTS = "https://aws.github.io/eks-charts"
OPTIONAL_STACK_KEYS = {"ingress.wafAclArn", "ingress.accessLogs.bucket"}
REPLICAS = {"dev": "1", "prod": "2"}
TAGS = ("team-owner", "project-name", "app-name", "repo-name", "env-type")


def applications(env: str, **kwargs: Any) -> dict[str, Doc]:
    docs = render_root(env, **kwargs)
    assert all(d["kind"] == "Application" and d["apiVersion"] == "argoproj.io/v1alpha1" for d in docs)
    assert sorted(d["metadata"]["name"] for d in docs) == ["calculator", "platform"]
    return {d["metadata"]["name"]: d for d in docs}


def parameters(source: Doc) -> dict[str, str]:
    return {p["name"]: p["value"] for p in source["helm"]["parameters"]}


def fails(env: str, **kwargs: Any) -> str:
    result = run_helm("template", ROOT_CHART, root_args(env, **kwargs))
    assert result.returncode != 0
    return result.stderr


# ---------------------------------------------------------------- lint and shape


@pytest.mark.parametrize("env", ENVS)
def test_helm_lint_passes(env: str) -> None:
    result = run_helm("lint", ROOT_CHART, root_args(env))
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("env", ENVS)
def test_both_applications_target_the_registered_cluster_by_name(env: str) -> None:
    apps = applications(env)
    cluster = fictitious_values(env)["CLUSTER_NAME"]
    assert apps["calculator"]["spec"]["project"] == "calculator"
    assert apps["platform"]["spec"]["project"] == "platform"
    assert apps["calculator"]["spec"]["destination"] == {
        "name": cluster,
        "namespace": "calculator",
    }
    assert apps["platform"]["spec"]["destination"] == {
        "name": cluster,
        "namespace": CONTROLLER,
    }
    for app in apps.values():
        assert app["metadata"]["namespace"] == "argocd"
        assert "server" not in app["spec"]["destination"]
        assert app["metadata"]["finalizers"] == ["resources-finalizer.argocd.argoproj.io"]


@pytest.mark.parametrize("env", ENVS)
def test_sync_policy_prunes_heals_and_retries_three_times(env: str) -> None:
    for app in applications(env).values():
        policy = app["spec"]["syncPolicy"]
        assert policy["automated"] == {"prune": True, "selfHeal": True}
        assert policy["retry"]["limit"] == 3
        assert policy["retry"]["backoff"]["duration"] and policy["retry"]["backoff"]["factor"] == 2
        assert not any(option.startswith("CreateNamespace") for option in policy["syncOptions"])
        assert "managedNamespaceMetadata" not in policy


@pytest.mark.parametrize("env", ENVS)
def test_ignore_differences_cover_replicas_webhook_ca_bundle_and_tls_secret(
    env: str,
) -> None:
    for app in applications(env).values():
        ignored = {(i.get("group", ""), i["kind"]): i for i in app["spec"]["ignoreDifferences"]}
        assert ignored[("apps", "Deployment")]["jsonPointers"] == ["/spec/replicas"]
        for kind in ("MutatingWebhookConfiguration", "ValidatingWebhookConfiguration"):
            entry = ignored[("admissionregistration.k8s.io", kind)]
            assert entry["jqPathExpressions"] == [".webhooks[]?.clientConfig.caBundle"]
        secret = ignored[("", "Secret")]
        assert secret["name"] == "aws-load-balancer-tls" and secret["jsonPointers"] == ["/data"]
        assert len(ignored) == 4


# ---------------------------------------------------------------- calculator


@pytest.mark.parametrize("env", ENVS)
def test_calculator_reads_the_chart_at_the_recorded_commit_with_the_digest(
    env: str,
) -> None:
    release = yaml.safe_load((FIXTURES / "eks" / env / "values.yaml").read_text("utf-8"))["release"]
    spec = applications(env)["calculator"]["spec"]
    (source,) = spec["sources"]
    assert source["repoURL"] == fictitious_values(env)["THIS_REPO_URL"]
    assert source["path"] == "chart"
    assert source["targetRevision"] == release["chartRevision"]
    assert re.fullmatch(r"[0-9a-f]{40}", source["targetRevision"])
    assert source["helm"]["releaseName"] == "calculator"
    assert source["helm"]["valueFiles"] == [f"values-{env}.yaml"]
    params = parameters(source)
    assert params["image.digest"] == release["imageDigest"]
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", params["image.digest"])
    assert params["envType"] == env and params["namespace.create"] == "false"


@pytest.mark.parametrize("env", ENVS)
def test_calculator_receives_the_stack_values_as_parameters(env: str) -> None:
    (source,) = applications(env)["calculator"]["spec"]["sources"]
    params = parameters(source)
    for key, value in stack_values(env).items():
        assert params[key] == value
    strings = [p for p in source["helm"]["parameters"] if p["name"] != "namespace.create"]
    assert all(p.get("forceString") is True for p in strings)


@pytest.mark.parametrize("env", ENVS)
def test_the_chart_renders_with_the_parameters_of_the_application(env: str) -> None:
    (source,) = applications(env)["calculator"]["spec"]["sources"]
    result = chart_template(env, source, drop=())
    assert result.returncode == 0, result.stderr


def chart_template(env: str, source: Doc, drop: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    args = [
        "-f",
        str(REPO / "chart" / f"values-{env}.yaml"),
        "--namespace",
        "calculator",
    ]
    for p in source["helm"]["parameters"]:
        if p["name"] not in drop:
            args += [
                "--set-string" if p.get("forceString") else "--set",
                f"{p['name']}={p['value']}",
            ]
    return subprocess.run(  # noqa: S603 - fixed arguments, helm found on PATH
        [find_helm() or "helm", "template", "calculator", str(REPO / "chart"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_prod_without_a_web_acl_is_refused_by_the_chart() -> None:
    (source,) = applications("prod")["calculator"]["spec"]["sources"]
    assert "ingress.wafAclArn" in parameters(source)
    refused = chart_template("prod", source, drop=("ingress.wafAclArn",))
    assert refused.returncode != 0 and "wafAclArn" in refused.stderr
    (dev_source,) = applications("dev")["calculator"]["spec"]["sources"]
    assert "ingress.wafAclArn" not in parameters(dev_source)


def test_the_root_passes_the_acl_only_when_it_is_given() -> None:
    (source,) = applications("prod", drop=("stack.ingress.wafAclArn",))["calculator"]["spec"]["sources"]
    assert "ingress.wafAclArn" not in parameters(source)
    assert WAF_ARN not in yaml.safe_dump(source)


# ---------------------------------------------------------------- platform


@pytest.mark.parametrize("env", ENVS)
def test_platform_installs_the_pinned_controller_with_its_values_and_operator_rbac(
    env: str,
) -> None:
    release = yaml.safe_load((FIXTURES / "eks" / env / "values.yaml").read_text("utf-8"))["release"]
    fictitious = fictitious_values(env)
    chart, values, rbac = applications(env)["platform"]["spec"]["sources"]
    assert chart["repoURL"] == EKS_CHARTS and chart["chart"] == CONTROLLER
    assert chart["targetRevision"] == release["controllerVersion"] == "3.6.0"
    assert chart["helm"]["releaseName"] == CONTROLLER
    assert chart["helm"]["valueFiles"] == ["$values/chart-addons/aws-load-balancer-controller.values.yaml"]
    assert values == {
        "repoURL": fictitious["THIS_REPO_URL"],
        "targetRevision": release["chartRevision"],
        "ref": "values",
    }
    assert rbac == {
        "repoURL": fictitious["THIS_REPO_URL"],
        "targetRevision": release["chartRevision"],
        "path": "chart-addons",
        "directory": {"include": "operator-rbac.yaml"},
    }
    params = parameters(chart)
    expected = {
        "clusterName": fictitious["CLUSTER_NAME"],
        "region": "us-east-2",
        "vpcId": "vpc-0123456789abcdef0",
        "replicaCount": REPLICAS[env],
        **{f"defaultTags.{tag}": value for tag, value in tag_values(env).items()},
    }
    assert params == expected
    forced = {p["name"] for p in chart["helm"]["parameters"] if p.get("forceString")}
    assert forced == set(expected) - {"replicaCount"}


def tag_values(env: str) -> dict[str, str]:
    chart_values = yaml.safe_load((REPO / "chart" / "values.yaml").read_text("utf-8"))
    return {**chart_values["tags"], "env-type": env}


def test_the_tags_of_the_controller_are_the_five_mandatory_ones() -> None:
    assert sorted(tag_values("dev")) == sorted(TAGS)


def test_the_controller_values_file_names_the_release_and_has_no_namespace_of_its_own() -> None:
    values = yaml.safe_load((REPO / "chart-addons" / "aws-load-balancer-controller.values.yaml").read_text("utf-8"))
    assert values["fullnameOverride"] == CONTROLLER
    assert values["serviceAccount"]["name"] == CONTROLLER
    assert "namespace" not in values and "defaultTags" not in values


# ---------------------------------------------------------------- refused inputs


@pytest.mark.parametrize(
    "version",
    [
        "",
        "latest",
        "*",
        ">=3.6.0",
        "^3.6.0",
        "~3.6",
        "3.6",
        "v3.6.0",
        "3.6.0 - 3.7.0",
        "3.6.x",
    ],
)
def test_a_controller_version_that_is_not_exact_is_refused(version: str) -> None:
    message = fails("dev", set_values={"release.controllerVersion": version})
    assert "controllerVersion" in message


@pytest.mark.parametrize(
    "digest",
    ["", "latest", "sha256:abc", "v1.2.3", "sha256:" + "A" * 64, "sha256:" + "a" * 65],
)
def test_an_image_that_is_not_a_digest_is_refused(digest: str) -> None:
    assert "imageDigest" in fails("dev", set_values={"release.imageDigest": digest})


@pytest.mark.parametrize("revision", ["", "main", "1" * 39, "1" * 41, "G" * 40, "1" * 40 + "\n"])
def test_a_chart_revision_that_is_not_a_full_commit_is_refused(revision: str) -> None:
    assert "chartRevision" in fails("dev", set_values={"release.chartRevision": revision})


@pytest.mark.parametrize("env", ENVS)
def test_each_missing_deploy_time_value_stops_the_render_and_names_the_key(
    env: str,
) -> None:
    required = [k for k in stack_values(env) if k not in OPTIONAL_STACK_KEYS]
    assert len(required) >= 15
    for key in required:
        message = fails(env, drop=(f"stack.{key}",))
        assert f"stack.{key}" in message
        assert stack_values(env)[key] not in message
    for name in ("repoUrl", "clusterName", "vpcId"):
        assert name in fails(env, drop=(name,))


def test_an_unknown_stack_value_is_refused() -> None:
    assert "stack.extra" in fails("dev", set_values={"stack.extra": "x"})


def test_an_unknown_environment_is_refused() -> None:
    assert "envType" in fails("dev", set_values={"envType": "staging"})


# ---------------------------------------------------------------- one template, two environments


def normalized(env: str) -> str:
    docs = render_root(env)
    for doc in docs:
        for source in doc["spec"]["sources"]:
            if "helm" in source:
                source["helm"]["parameters"] = [
                    p for p in source["helm"]["parameters"] if p["name"] != "ingress.wafAclArn"
                ]
    text = yaml.safe_dump(docs)
    release = yaml.safe_load((FIXTURES / "eks" / env / "values.yaml").read_text("utf-8"))["release"]
    swaps = {
        release["imageDigest"]: "DIGEST",
        release["chartRevision"]: "COMMIT",
        fictitious_values(env)["CLUSTER_NAME"]: "CLUSTER",
        fictitious_values(env)["THIS_REPO_URL"]: "REPO",
        f"https://{env}.example.invalid": "ORIGIN",
        f"values-{env}.yaml": "values-ENV.yaml",
        f"{env}.example.invalid": "ORIGIN",
    }
    for old, new in swaps.items():
        text = text.replace(old, new)
    text = re.sub(r"(name: envType\n\s+value: )(dev|prod)", r"\1ENV", text)
    text = re.sub(r"(defaultTags.env-type\n\s+value: )(dev|prod)", r"\1ENV", text)
    text = re.sub(r"(name: replicaCount\n\s+value: )'?[12]'?", r"\1N", text)
    return text


def test_dev_and_prod_differ_only_by_the_environment_files_and_the_fixture_folder() -> None:
    assert normalized("dev") == normalized("prod")


def test_the_templates_do_not_name_an_environment() -> None:
    for path in (ROOT_CHART / "templates").glob("*"):
        lines = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not ('list "dev" "prod"' in line or "must be dev or prod" in line)
        ]
        assert not re.search(r"\b(dev|prod)\b", "\n".join(lines)), path.name


def test_no_application_targets_the_cluster_autoscaler() -> None:
    for env in ENVS:
        text = yaml.safe_dump(render_root(env)).lower()
        assert "autoscaler" not in text


# ---------------------------------------------------------------- nothing deploy-time in Git


def test_no_stack_value_is_in_a_committed_manifest() -> None:
    values = {v for env in ENVS for v in stack_values(env).values() if "example" in v}
    values |= {fictitious_values(env)[k] for env in ENVS for k in ("THIS_REPO_URL", "CONFIG_REPO_URL")}
    for path in manifest_files() + [REPO / "chart-addons" / "aws-load-balancer-controller.values.yaml"]:
        text = path.read_text(encoding="utf-8")
        for value in values:
            assert value not in text, path.name
    assert WAF_ARN not in "".join(p.read_text("utf-8") for p in manifest_files())


def test_the_fixtures_hold_only_the_three_recorded_values() -> None:
    for env in ENVS:
        data = yaml.safe_load((FIXTURES / "eks" / env / "values.yaml").read_text("utf-8"))
        assert set(data) == {"release"} and set(data["release"]) == {
            "imageDigest",
            "chartRevision",
            "controllerVersion",
        }
    assert sorted(p.name for p in (FIXTURES / "eks").iterdir()) == ["dev", "prod"]
