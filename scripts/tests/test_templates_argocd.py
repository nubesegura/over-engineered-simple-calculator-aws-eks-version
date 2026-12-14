"""Template tests of the Argo CD stack (spec 002, tasks I2.1 to I2.3): YAML load, no AWS."""

from __future__ import annotations

import json
import re
from typing import Any

import cfn_deploy
import pytest
from conftest import gitops_module
from test_templates_m2 import REPO, TEMPLATES, as_list, env_parameters, load_cfn, of_type

_CONTRACT = gitops_module("event_contract")
DETAIL_FIELDS = _CONTRACT.DETAIL_FIELDS
EVENT_DETAIL_TYPE = _CONTRACT.EVENT_DETAIL_TYPE
EVENT_SOURCE = _CONTRACT.EVENT_SOURCE
ENVS = ["dev", "prod"]
CONFIG_REPOSITORIES = {
    "dev": "over-engineered-simple-calculator-gitops",
    "prod": "over-engineered-simple-calculator-gitops-prod",
}
MANDATORY_TAGS = {
    "team-owner": "TagTeamOwner",
    "project-name": "TagProjectName",
    "app-name": "TagAppName",
    "repo-name": "TagRepoName",
    "env-type": "EnvType",
}
NO_ECHO = ["IdcInstanceArn", "IdcRegion", "ArgoCdAdminIdentityId", "CodeConnectionArn"]


@pytest.fixture(scope="module")
def argocd() -> dict[str, Any]:
    return load_cfn("argocd.yaml")


def props(template: dict[str, Any], name: str) -> dict[str, Any]:
    result: dict[str, Any] = template["Resources"][name]["Properties"]
    return result


def assert_mandatory_tags(properties: dict[str, Any], where: str) -> None:
    tags = {t["Key"]: t["Value"] for t in properties["Tags"]}
    assert {k: v["Ref"] for k, v in tags.items() if k in MANDATORY_TAGS} == MANDATORY_TAGS, where


def statement(document: dict[str, Any], sid: str) -> dict[str, Any]:
    (found,) = [s for s in document["Statement"] if s["Sid"] == sid]
    result: dict[str, Any] = found
    return result


# ---------------------------------------------------------------- role and inline policy (I2.1)


def test_role_trusts_only_the_capability_service(argocd: dict[str, Any]) -> None:
    p = props(argocd, "CapabilityRole")
    assert p["RoleName"]["Fn::Sub"] == "iamr-${RegionCode}-${Context}-eks-argocd-${EnvType}"
    assert p["MaxSessionDuration"] == 3600
    assert "PermissionsBoundary" not in p  # team decision 2026-10-05 (gap IAM-11)
    assert "ManagedPolicyArns" not in p
    (trust,) = p["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Effect"] == "Allow"
    assert trust["Principal"] == {"Service": "capabilities.eks.amazonaws.com"}
    assert sorted(trust["Action"]) == ["sts:AssumeRole", "sts:TagSession"]
    assert "Condition" not in trust or "*" not in json.dumps(trust["Condition"])
    assert_mandatory_tags(p, "CapabilityRole")


def test_inline_policy_has_exactly_two_statements(argocd: dict[str, Any]) -> None:
    (policy,) = props(argocd, "CapabilityRole")["Policies"]
    assert policy["PolicyName"]["Fn::Sub"] == "iamp-${RegionCode}-${Context}-eks-argocd-${EnvType}"
    document = policy["PolicyDocument"]
    assert len(document["Statement"]) == 2

    connection = statement(document, "ReadBothRepositoriesThroughTheConnection")
    assert connection["Effect"] == "Allow"
    assert connection["Action"] == "codeconnections:UseConnection"
    assert connection["Resource"] == {"Ref": "CodeConnectionArn"}
    condition = connection["Condition"]
    assert set(condition) == {"StringEquals"}
    values = condition["StringEquals"]
    assert set(values) == {"codeconnections:FullRepositoryId", "codeconnections:ProviderPermissionsRequired"}
    assert values["codeconnections:ProviderPermissionsRequired"] == "read_only"
    assert values["codeconnections:FullRepositoryId"] == [
        {"Fn::Sub": "${GitHubOrganization}/${TagRepoName}"},
        {"Fn::Sub": "${GitHubOrganization}/${ConfigRepositoryName}"},
    ]

    events = statement(document, "PublishNotificationsToTheDefaultBus")
    assert events["Effect"] == "Allow" and events["Action"] == "events:PutEvents"
    assert events["Resource"] == {
        "Fn::Sub": "arn:${AWS::Partition}:events:${AWS::Region}:${AWS::AccountId}:event-bus/default"
    }
    assert events["Condition"] == {"StringEquals": {"events:source": EVENT_SOURCE}}


def test_policy_has_no_wildcard_action_or_resource(argocd: dict[str, Any]) -> None:
    (policy,) = props(argocd, "CapabilityRole")["Policies"]
    for s in policy["PolicyDocument"]["Statement"]:
        assert all("*" not in action for action in as_list(s["Action"]))
        assert all("*" not in json.dumps(resource) for resource in as_list(s["Resource"]))


def test_connection_is_never_a_resource_of_the_stack(argocd: dict[str, Any]) -> None:
    types = {r["Type"] for r in argocd["Resources"].values()}
    assert "AWS::CodeConnections::Connection" not in types
    assert "AWS::CodeStarConnections::Connection" not in types
    assert not any(t.startswith("AWS::SSO::") or t.startswith("AWS::IdentityStore::") for t in types)


# ---------------------------------------------------------------- capability and parameters (I2.2)


def test_capability_is_argocd_with_a_fixed_name_and_retain(argocd: dict[str, Any]) -> None:
    p = props(argocd, "ArgoCdCapability")
    assert argocd["Resources"]["ArgoCdCapability"]["Type"] == "AWS::EKS::Capability"
    assert p["CapabilityName"]["Fn::Sub"] == "ekscp-${RegionCode}-${Context}-argocd-${EnvType}"
    assert p["Type"] == "ARGOCD"
    assert p["DeletePropagationPolicy"] == "RETAIN"
    assert p["RoleArn"] == {"Fn::GetAtt": ["CapabilityRole", "Arn"]}
    assert "-eks-cluster-" in json.dumps(p["ClusterName"]) and "ClusterName" in json.dumps(p["ClusterName"])
    assert_mandatory_tags(p, "ArgoCdCapability")
    assert of_type(argocd, "AWS::EKS::Capability").keys() == {"ArgoCdCapability"}


def test_capability_configuration_maps_only_the_owner_to_admin(argocd: dict[str, Any]) -> None:
    config = props(argocd, "ArgoCdCapability")["Configuration"]
    assert set(config) == {"ArgoCd"}
    argo = config["ArgoCd"]
    assert argo["Namespace"] == "argocd"
    assert argo["AwsIdc"] == {"IdcInstanceArn": {"Ref": "IdcInstanceArn"}, "IdcRegion": {"Ref": "IdcRegion"}}
    (mapping,) = argo["RbacRoleMappings"]
    assert mapping["Role"] == "ADMIN"
    assert mapping["Identities"] == [{"Id": {"Ref": "ArgoCdAdminIdentityId"}, "Type": "SSO_USER"}]
    assert "NetworkAccess" not in argo  # public endpoint behind the sign-in (owner decision, IB-05 later)


@pytest.mark.parametrize("name", NO_ECHO)
def test_identity_center_and_connection_parameters_are_secret_and_have_no_default(
    argocd: dict[str, Any], name: str
) -> None:
    parameter = argocd["Parameters"][name]
    assert parameter["NoEcho"] is True
    assert "Default" not in parameter
    assert parameter["Type"] == "String"
    assert "AllowedPattern" in parameter  # format check before anything is created


@pytest.mark.parametrize("name", NO_ECHO)
def test_secret_parameters_are_not_echoed(argocd: dict[str, Any], name: str) -> None:
    for section in ("Outputs", "Metadata", "Conditions", "Mappings"):
        assert name not in json.dumps(argocd.get(section, {})), section
    for node in walk(argocd):
        if isinstance(node, dict) and "Description" in node and isinstance(node["Description"], (dict, str)):
            assert name not in json.dumps(node["Description"]), "Description"
    # the only places that read them: the capability (Identity Center values) and the role policy (connection)
    users = {
        logical for logical, resource in argocd["Resources"].items() if re.search(rf'"{name}"', json.dumps(resource))
    }
    expected = {"CodeConnectionArn": {"CapabilityRole"}}.get(name, {"ArgoCdCapability"})
    assert users == expected


def walk(node: Any) -> Any:
    yield node
    children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else []
    for child in children:
        yield from walk(child)


def test_outputs_hold_names_and_the_role_arn(argocd: dict[str, Any]) -> None:
    outputs = argocd["Outputs"]
    assert set(outputs) == {"CapabilityName", "RoleName", "RoleArn"}
    assert outputs["CapabilityName"]["Value"] == props(argocd, "ArgoCdCapability")["CapabilityName"]
    assert outputs["RoleName"]["Value"] == {"Ref": "CapabilityRole"}
    assert outputs["RoleArn"]["Value"] == {"Fn::GetAtt": ["CapabilityRole", "Arn"]}


@pytest.mark.parametrize("env", ENVS)
def test_parameter_files_hold_repository_and_organization_names_only(env: str, argocd: dict[str, Any]) -> None:
    values = env_parameters(env)
    for name in NO_ECHO:
        assert name not in values, f"{name} must come from CFN_PARAM_{name}, never from a file"
    assert re.fullmatch(argocd["Parameters"]["GitHubOrganization"]["AllowedPattern"], values["GitHubOrganization"])
    assert re.fullmatch(argocd["Parameters"]["ConfigRepositoryName"]["AllowedPattern"], values["ConfigRepositoryName"])
    assert values["ConfigRepositoryName"] == CONFIG_REPOSITORIES[env]


def test_each_environment_names_its_own_configuration_repository_and_never_this_one() -> None:
    names = {env: env_parameters(env)["ConfigRepositoryName"] for env in ENVS}
    assert len(set(names.values())) == len(ENVS), "one configuration repository per environment"
    for env in ENVS:
        data = json.loads((REPO / "parameters" / f"{env}.json").read_text(encoding="utf-8"))
        assert names[env] != data["Tags"]["repo-name"], "the configuration repository is not this repository"


@pytest.mark.parametrize("env", ENVS)
def test_every_parameter_without_default_is_supplied_by_file_tags_or_pipeline(env: str) -> None:
    declared = cfn_deploy.template_parameters(TEMPLATES / "argocd.yaml")
    supplied = set(env_parameters(env)) | set(cfn_deploy.TAG_PARAMETERS)
    missing = {name for name, default in declared.items() if default is None and name not in supplied}
    assert missing == set(NO_ECHO)  # only these come through CFN_PARAM_<Name>


@pytest.mark.parametrize("env", ENVS)
def test_deploy_fails_without_the_pipeline_values_and_accepts_them(env: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in NO_ECHO:
        monkeypatch.delenv(f"CFN_PARAM_{name}", raising=False)
    with pytest.raises(cfn_deploy.DeployError) as error:
        cfn_deploy.stack_parameters(env, TEMPLATES / "argocd.yaml")
    assert all(name in str(error.value) for name in NO_ECHO)
    for name in NO_ECHO:
        monkeypatch.setenv(f"CFN_PARAM_{name}", "fictitious")
    result = {
        p["ParameterKey"]: p["ParameterValue"] for p in cfn_deploy.stack_parameters(env, TEMPLATES / "argocd.yaml")
    }
    assert all(result[name] == "fictitious" for name in NO_ECHO)
    assert result["EnvType"] == env


def test_stack_unit_sits_between_storage_and_alarms_without_replacement_allowance() -> None:
    stacks = json.loads((TEMPLATES / "stacks.json").read_text(encoding="utf-8"))
    for env, entries in stacks["environments"].items():
        units = [e["unit"] for e in entries]
        assert units.index("argocd") == units.index("storage") + 1 == units.index("alarms") - 1
        (entry,) = [e for e in entries if e["unit"] == "argocd"]
        assert entry == {
            "unit": "argocd",
            "stack": f"stk-useast2-oecalc-eks-argocd-{env}",
            "template": "templates/argocd.yaml",
            "sam": False,
        }  # no allowReplacement: the change set guard stops a capability replacement (design 8.7)


def test_nothing_in_the_template_holds_an_account_id_or_email() -> None:
    text = (TEMPLATES / "argocd.yaml").read_text(encoding="utf-8")
    assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", text)
    assert "@" not in text.replace("!Sub", "")


# ---------------------------------------------------------------- rule, dead-letter queue and alarm (I2.3)


def test_rule_matches_the_notification_events_of_this_account(argocd: dict[str, Any]) -> None:
    rule = props(argocd, "SyncRule")
    assert argocd["Resources"]["SyncRule"]["Type"] == "AWS::Events::Rule"
    assert rule["Name"]["Fn::Sub"] == "evr-${RegionCode}-${Context}-eks-argocd-sync-${EnvType}"
    assert rule["State"] == "ENABLED"
    assert "EventBusName" not in rule  # the default bus
    pattern = rule["EventPattern"]
    assert set(pattern) == {"source", "detail-type", "account"}
    assert pattern["source"] == [EVENT_SOURCE]
    assert pattern["detail-type"] == [EVENT_DETAIL_TYPE]
    assert pattern["account"] == [{"Ref": "AWS::AccountId"}]
    assert_mandatory_tags(rule, "SyncRule")


def test_rule_target_is_the_alerts_topic_with_transformer_retry_and_dlq(argocd: dict[str, Any]) -> None:
    (target,) = props(argocd, "SyncRule")["Targets"]
    assert target["Arn"] == {
        "Fn::ImportValue": {"Fn::Sub": "stk-${RegionCode}-${Context}-eks-security-${EnvType}:AlertsTopicArn"}
    }
    assert target["RetryPolicy"] == {"MaximumRetryAttempts": 8, "MaximumEventAgeInSeconds": 3600}
    assert target["DeadLetterConfig"] == {"Arn": {"Fn::GetAtt": ["SyncEventsDeadLetterQueue", "Arn"]}}
    transformer = target["InputTransformer"]
    paths = transformer["InputPathsMap"]
    assert set(paths) == set(DETAIL_FIELDS)
    assert all(paths[field] == f"$.detail.{field}" for field in DETAIL_FIELDS)
    template = transformer["InputTemplate"]
    assert all(f"<{field}>" in template for field in DETAIL_FIELDS)


def test_dead_letter_queue_is_encrypted_named_and_tagged(argocd: dict[str, Any]) -> None:
    queue = props(argocd, "SyncEventsDeadLetterQueue")
    assert queue["QueueName"]["Fn::Sub"] == "sqs-${RegionCode}-${Context}-eks-argocd-events-dlq-${EnvType}"
    assert "DataKeyAlias" in json.dumps(queue["KmsMasterKeyId"]) and "-security-" in json.dumps(queue["KmsMasterKeyId"])
    assert queue["MessageRetentionPeriod"] == 1209600
    assert queue["ReceiveMessageWaitTimeSeconds"] == 20
    assert_mandatory_tags(queue, "SyncEventsDeadLetterQueue")


def test_queue_policy_allows_only_this_rule_and_denies_insecure_transport(argocd: dict[str, Any]) -> None:
    policy = props(argocd, "SyncEventsDeadLetterQueuePolicy")
    assert policy["Queues"] == [{"Ref": "SyncEventsDeadLetterQueue"}]
    document = policy["PolicyDocument"]
    assert len(document["Statement"]) == 2
    send = statement(document, "OnlyThisRuleSendsFailedEvents")
    assert send["Effect"] == "Allow" and send["Principal"] == {"Service": "events.amazonaws.com"}
    assert send["Action"] == "sqs:SendMessage"
    assert send["Resource"] == {"Fn::GetAtt": ["SyncEventsDeadLetterQueue", "Arn"]}
    assert send["Condition"] == {"ArnEquals": {"aws:SourceArn": {"Fn::GetAtt": ["SyncRule", "Arn"]}}}
    deny = statement(document, "DenyInsecureTransport")
    assert deny["Effect"] == "Deny" and deny["Principal"] == "*"
    assert deny["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
    assert deny["Resource"] == {"Fn::GetAtt": ["SyncEventsDeadLetterQueue", "Arn"]}


def test_alarm_fires_on_any_visible_message_and_notifies_the_alerts_topic(argocd: dict[str, Any]) -> None:
    alarms = of_type(argocd, "AWS::CloudWatch::Alarm")
    assert set(alarms) == {"SyncEventsDeadLetterAlarm"}
    alarm = props(argocd, "SyncEventsDeadLetterAlarm")
    assert alarm["AlarmName"]["Fn::Sub"] == "alrm-${RegionCode}-${Context}-eks-argocd-dlq-${EnvType}"
    assert (alarm["Namespace"], alarm["MetricName"]) == ("AWS/SQS", "ApproximateNumberOfMessagesVisible")
    assert alarm["Threshold"] == 0 and alarm["ComparisonOperator"] == "GreaterThanThreshold"
    assert alarm["Statistic"] == "Maximum" and alarm["EvaluationPeriods"] == 1
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["Dimensions"] == [
        {"Name": "QueueName", "Value": {"Fn::GetAtt": ["SyncEventsDeadLetterQueue", "QueueName"]}}
    ]
    (action,) = alarm["AlarmActions"]
    assert "AlertsTopicArn" in json.dumps(action) and "-security-" in json.dumps(action)
    assert_mandatory_tags(alarm, "SyncEventsDeadLetterAlarm")


def test_the_stack_has_the_agreed_resources_only(argocd: dict[str, Any]) -> None:
    assert {r["Type"] for r in argocd["Resources"].values()} == {
        "AWS::IAM::Role",
        "AWS::EKS::Capability",
        "AWS::Events::Rule",
        "AWS::SQS::Queue",
        "AWS::SQS::QueuePolicy",
        "AWS::CloudWatch::Alarm",
    }
