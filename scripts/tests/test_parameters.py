"""The parameter files hold every per-environment difference, so they must stay in step."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MANDATORY_TAGS = {"team-owner", "project-name", "app-name", "repo-name", "env-type"}


def load(env: str) -> dict[str, dict[str, str]]:
    data: dict[str, dict[str, str]] = json.loads((REPO / "parameters" / f"{env}.json").read_text(encoding="utf-8"))
    return data


def test_dev_and_prod_have_the_same_keys() -> None:
    dev, prod = load("dev"), load("prod")
    assert set(dev["Parameters"]) == set(prod["Parameters"])
    assert set(dev["Tags"]) == set(prod["Tags"])


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_environment_identity_and_mandatory_tags(env: str) -> None:
    config = load(env)
    assert config["Parameters"]["EnvType"] == env
    assert config["Tags"]["env-type"] == env
    assert set(config["Tags"]) == MANDATORY_TAGS
    assert config["Tags"]["repo-name"] == "over-engineered-simple-calculator-aws-eks-version"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_values_are_strings_and_hold_no_account_id_or_email(env: str) -> None:
    for key, value in load(env)["Parameters"].items():
        assert isinstance(value, str), key
        assert "@" not in value, key
    # Only the public regional ELB log delivery account may look like an account id.
    twelve_digits = [k for k, v in load(env)["Parameters"].items() if v.isdigit() and len(v) == 12]
    assert twelve_digits == ["ElbLogDeliveryAccountId"]


def test_production_controls_are_on_and_dev_is_cheap() -> None:
    dev, prod = load("dev")["Parameters"], load("prod")["Parameters"]
    assert prod["KmsDeletionWindowDays"] == "30" and dev["KmsDeletionWindowDays"] == "7"
    assert prod["EnableFlowLogs"] == "true" and dev["EnableFlowLogs"] == "false"
    assert prod["NatGatewayPerAz"] == "true" and prod["NatSchedulerEnabled"] == "false"
    assert dev["NatGatewayPerAz"] == "false" and dev["NatSchedulerEnabled"] == "true"
    assert prod["DbMultiAz"] == "true" and prod["DbDeletionProtection"] == "true"
    assert dev["DbMultiAz"] == "false" and dev["DbDeletionProtection"] == "false"
    assert int(prod["DbBackupRetentionDays"]) == 15 and int(dev["DbBackupRetentionDays"]) == 1
    assert prod["EnableBastion"] == "false" and dev["EnableBastion"] == "true"
    assert prod["EnableDbLogExports"] == "true" and dev["EnableDbLogExports"] == "false"
    assert prod["ForceDestroyData"] == "false" and dev["ForceDestroyData"] == "true"
    assert int(prod["LogRetentionDays"]) == 90 and int(prod["AlbLogRetentionDays"]) >= 90
    assert "WafAclArn" not in prod and "WafAclArn" not in dev  # the ARN is read from SSM by name
    assert dev["WafAclParameterName"] == "" and prod["WafAclParameterName"].startswith("/")  # prod only


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_baseline_connection_parameter_name_is_a_path_not_a_value(env: str) -> None:
    name = load(env)["Parameters"]["BaselineConnectionParameterName"]
    assert name.startswith("/") and "arn:" not in name and not any(c.isdigit() and len(name) == 12 for c in name)


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_argocd_parameters_are_names_only_and_the_identity_center_values_stay_out(env: str) -> None:
    parameters = load(env)["Parameters"]
    assert parameters["GitHubOrganization"] and parameters["ConfigRepositoryName"]
    for secret in ("IdcInstanceArn", "IdcRegion", "ArgoCdAdminIdentityId", "CodeConnectionArn"):
        assert secret not in parameters  # they arrive as CFN_PARAM_<Name> from GitHub environment values


def test_each_environment_names_its_own_configuration_repository() -> None:
    expected = {
        "dev": "over-engineered-simple-calculator-gitops",
        "prod": "over-engineered-simple-calculator-gitops-prod",
    }
    names = {env: load(env)["Parameters"]["ConfigRepositoryName"] for env in expected}
    assert names == expected
    assert len(set(names.values())) == 2
    for env in expected:
        assert names[env] != load(env)["Tags"]["repo-name"]  # never this repository


def test_stacks_list_has_the_agreed_order_and_names() -> None:
    stacks = json.loads((REPO / "templates" / "stacks.json").read_text(encoding="utf-8"))
    order = [
        "security",
        "network",
        "registry",
        "scheduler",
        "database",
        "rotation",
        "cluster",
        "deploy",
    ]
    # storage is deployed after the cluster because it owns the ingestion pod identity association
    # argocd follows storage (spec 002): the capability needs the cluster and the alerts topic, and nothing needs it
    order += ["bastion", "storage", "argocd", "alarms"]
    for env, entries in stacks["environments"].items():
        assert [e["unit"] for e in entries] == order
        for entry in entries:
            assert entry["stack"] == f"stk-useast2-oecalc-eks-{entry['unit']}-{env}"
            assert entry["template"] == f"templates/{entry['unit']}.yaml"
