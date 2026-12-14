"""Tests of scripts/post_destroy_check.py with a faked AWS CLI (read-only calls only)."""

from __future__ import annotations

import argparse
import re
from typing import Any

import post_destroy_check as check
import pytest
import yaml
from conftest import REPO, FakeCli, Reply

REPO_NAME = "over-engineered-simple-calculator-aws-eks-version"
ACCT = "123456789012"
NAT_ARN = f"arn:aws:ec2:us-east-2:{ACCT}:natgateway/nat-1"
CLUSTER_ARN = f"arn:aws:eks:us-east-2:{ACCT}:cluster/eksc-useast2-oecalc-dev"
ALB_ARN = f"arn:aws:elasticloadbalancing:us-east-2:{ACCT}:loadbalancer/app/k8s-x/abc"
KEY_ARN = f"arn:aws:kms:us-east-2:{ACCT}:key/1111"
TOPIC_ARN = f"arn:aws:sns:us-east-2:{ACCT}:sns-useast2-oecalc-eks-alerts-dev"
CONNECTION_ARN = f"arn:aws:codeconnections:us-east-2:{ACCT}:connection/00000000-0000-0000-0000-000000000000"
CAPABILITY_ROLE = "iamr-useast2-oecalc-eks-argocd-dev"


class Account:
    """What the faked account holds; each field is the answer of one read-only call."""

    def __init__(self) -> None:
        self.tagged: list[str] = []
        self.responses: dict[str, Any] = {
            "ec2 describe-nat-gateways": {"NatGateways": [{"State": "deleted"}]},
            "eks describe-cluster": Reply(returncode=254, stderr="ResourceNotFoundException"),
            "elbv2 describe-load-balancers": Reply(returncode=254, stderr="LoadBalancerNotFound"),
            "kms describe-key": {"KeyMetadata": {"KeyState": "PendingDeletion"}},
            "scheduler list-schedules": {"Schedules": []},
            "iam list-roles": {"Roles": []},
            "iam list-role-tags": {"Tags": []},
            "secretsmanager list-secrets": {"SecretList": []},
            "logs describe-log-groups": {"logGroups": []},
            "logs list-tags-for-resource": {"tags": {}},
            "ssm get-parameters-by-path": {"Parameters": []},
            "events list-rules": {"Rules": []},
            "sqs list-queues": {},
            "cloudwatch describe-alarms": {"MetricAlarms": []},
            "eks list-clusters": {"clusters": []},
            "eks list-capabilities": {"capabilities": []},
            "eks list-access-entries": {"accessEntries": []},
            "sso-admin list-instances": {"Instances": []},
            "sso-admin list-applications": {"Applications": []},
            "ssm get-parameter": {"Parameter": {"Value": CONNECTION_ARN}},
            "codeconnections get-connection": {"Connection": {"ConnectionStatus": "AVAILABLE"}},
        }

    def __call__(self, args: list[str]) -> Reply | Any:
        key = " ".join(args[1:3])
        if key == "resourcegroupstaggingapi get-resources":
            return {"ResourceTagMappingList": [{"ResourceARN": arn} for arn in self.tagged]}
        answer = self.responses[key]
        return answer(args) if callable(answer) else answer


@pytest.fixture
def account(cli: FakeCli) -> Account:
    acc = Account()
    for key in ["resourcegroupstaggingapi get-resources", *acc.responses]:
        cli.on(key, acc)
    return acc


def args(**extra: Any) -> argparse.Namespace:
    base = {"repo_name": REPO_NAME, "env": "dev", "profile": None, "region": "us-east-2", "context": "oecalc"}
    return argparse.Namespace(**{**base, **extra})


COMPLETE = ("--idc-region", "us-east-2", "--connection-parameter", "/baseline/connection")


def run_main(*extra: str, complete: bool = True) -> int:
    """Run the check; by default with every input given, so that no check is skipped for an empty input."""
    return int(check.main(["--repo-name", REPO_NAME, "--env", "dev", *(COMPLETE if complete else ()), *extra]))


def test_an_empty_environment_is_clean(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_main() == 0
    assert "LEFT OVER: 0" in capsys.readouterr().out


def test_tombstones_and_pending_key_do_not_count(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.tagged = [NAT_ARN, CLUSTER_ARN, ALB_ARN, KEY_ARN]
    assert run_main() == 0
    out = capsys.readouterr().out
    assert "Tombstones already gone (not an error; the tag index keeps them for a while): 3" in out
    assert "Expected residues (not an error): 2" in out
    assert "PendingDeletion" in out


def test_a_live_nat_gateway_and_an_enabled_key_are_left_over(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.tagged = [NAT_ARN, KEY_ARN]
    account.responses["ec2 describe-nat-gateways"] = {"NatGateways": [{"State": "available"}]}
    account.responses["kms describe-key"] = {"KeyMetadata": {"KeyState": "Enabled"}}
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "tagged resource: ec2:natgateway/nat-1" in out
    assert "kms key: kms:key/1111 (Enabled)" in out


def test_a_cluster_that_is_still_deleting_is_a_tombstone_but_an_active_one_is_left(account: Account) -> None:
    account.tagged = [CLUSTER_ARN]
    account.responses["eks describe-cluster"] = {"cluster": {"status": "DELETING"}}
    assert run_main() == 0
    account.responses["eks describe-cluster"] = {"cluster": {"status": "ACTIVE"}}
    assert run_main() == 1


def test_a_live_load_balancer_is_left_over(account: Account) -> None:
    account.tagged = [ALB_ARN]
    account.responses["elbv2 describe-load-balancers"] = {"LoadBalancers": [{"State": {"Code": "active"}}]}
    assert run_main() == 1


def test_unknown_resource_types_are_never_stale(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.tagged = [TOPIC_ARN]
    assert run_main() == 1
    assert "tagged resource: sns:sns-useast2-oecalc-eks-alerts-dev" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("rest", "key", "empty", "live"),
    [
        ("subnet/subnet-1", "ec2 describe-subnets", {"Subnets": []}, {"Subnets": [{}]}),
        (
            "security-group/sg-1",
            "ec2 describe-security-groups",
            {"SecurityGroups": []},
            {"SecurityGroups": [{}]},
        ),
        ("elastic-ip/eipalloc-1", "ec2 describe-addresses", {"Addresses": []}, {"Addresses": [{}]}),
        ("security-group-rule/sgr-1", "ec2 describe-security-group-rules", {}, {"SecurityGroupRules": [{}]}),
        (
            "vpc-endpoint/vpce-1",
            "ec2 describe-vpc-endpoints",
            {"VpcEndpoints": [{"State": "deleted"}]},
            {"VpcEndpoints": [{"State": "available"}]},
        ),
    ],
)
def test_ec2_kinds_are_stale_only_when_gone(cli: FakeCli, rest: str, key: str, empty: Any, live: Any) -> None:
    arn = f"arn:aws:ec2:us-east-2:{ACCT}:{rest}"
    cli.on(key, empty)
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on(key, live)
    assert check.is_stale(arn, None, "us-east-2") is False


def test_unlisted_ec2_kinds_and_plain_names_are_never_stale() -> None:
    assert check.is_stale(f"arn:aws:ec2:us-east-2:{ACCT}:capacity-reservation/cr-1", None, "us-east-2") is False
    assert check.short("not-an-arn") == "not-an-arn"


def test_nodegroups_are_stale_when_missing(cli: FakeCli) -> None:
    cli.on("eks describe-nodegroup", {})
    arn = f"arn:aws:eks:us-east-2:{ACCT}:nodegroup/eksc-x/eksng-x/uuid"
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("eks describe-nodegroup", {"nodegroup": {"status": "ACTIVE"}})
    assert check.is_stale(arn, None, "us-east-2") is False
    assert check.is_stale(f"arn:aws:eks:us-east-2:{ACCT}:addon/c/vpc-cni/uuid", None, "us-east-2") is False


def test_target_groups_follow_the_load_balancer_rule(cli: FakeCli) -> None:
    arn = f"arn:aws:elasticloadbalancing:us-east-2:{ACCT}:targetgroup/k8s-x/abc"
    cli.on("elbv2 describe-target-groups", {"TargetGroups": []})
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("elbv2 describe-target-groups", {"TargetGroups": [{}]})
    assert check.is_stale(arn, None, "us-east-2") is False
    assert (
        check.is_stale(f"arn:aws:elasticloadbalancing:us-east-2:{ACCT}:listener/app/x/y/z", None, "us-east-2") is False
    )


def test_untagged_kinds_of_this_project_are_found_by_the_naming_convention(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["scheduler list-schedules"] = {
        "Schedules": [
            {"Name": "sch-useast2-oecalc-eks-nat-down-dev"},
            {"Name": "sch-useast2-oecalc-ecs-nat-dev"},
        ]
    }
    account.responses["iam list-roles"] = {
        "Roles": [
            {"RoleName": "iamr-useast2-oecalc-eks-nat-fnc-dev"},
            {"RoleName": "iamr-useast2-oecalc-eks-other-dev"},
            {"RoleName": "iamr-useast2-oecalc-ecs-task-dev"},
        ]
    }
    account.responses["iam list-role-tags"] = lambda command: (
        {"Tags": [{"Key": "repo-name", "Value": "someone-else"}]}
        if "other" in command[command.index("--role-name") + 1]
        else {"Tags": []}
    )
    account.responses["secretsmanager list-secrets"] = {
        "SecretList": [
            {"Name": "sm-useast2-oecalc-eks-app-dev"},
            {"Name": "sm-useast2-oecalc-eks-old-dev", "DeletedDate": 1},
            {"Name": "sm-useast2-oecalc-eks-foreign-dev", "Tags": [{"Key": "repo-name", "Value": "x"}]},
        ]
    }
    account.responses["logs describe-log-groups"] = {
        "logGroups": [
            {
                "logGroupName": "/aws/lambda/fnc-useast2-oecalc-eks-nat-dev",
                "arn": "arn:aws:logs:r:a:log-group:/aws/lambda/x:*",
            },
            {
                "logGroupName": "/aws/eks/eksc-useast2-oecalc-dev/cluster",
                "arn": "arn:aws:logs:r:a:log-group:/aws/eks/x:*",
            },
            {
                "logGroupName": "/aws/lambda/fnc-useast2-oecalc-ecs-x-dev",
                "arn": "arn:aws:logs:r:a:log-group:/y:*",
            },
        ]
    }
    account.responses["ssm get-parameters-by-path"] = {
        "Parameters": [{"Name": "/oecalc/dev/api-backends/eks/dns-name"}]
    }
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "scheduler schedule: sch-useast2-oecalc-eks-nat-down-dev" in out
    assert "ecs" not in out
    assert "iam role: iamr-useast2-oecalc-eks-nat-fnc-dev" in out
    assert "other-dev" not in out
    assert "secret: sm-useast2-oecalc-eks-app-dev" in out
    assert "sm-useast2-oecalc-eks-old-dev" in out
    assert "(scheduled for deletion)" in out
    assert "foreign" not in out
    assert "log group: /aws/lambda/fnc-useast2-oecalc-eks-nat-dev" in out
    assert "log group: /aws/eks/eksc-useast2-oecalc-dev/cluster" in out
    assert "ssm parameter: /oecalc/dev/api-backends/eks/dns-name" in out


def test_a_check_without_permission_is_reported_as_skipped(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["scheduler list-schedules"] = Reply(returncode=254, stderr="AccessDeniedException")
    assert run_main() == 3
    out = capsys.readouterr().out
    assert "SKIPPED (not verified): scheduler" in out and "INCOMPLETE" in out


def test_a_failing_read_gives_exit_code_2(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.responses["secretsmanager list-secrets"] = Reply(returncode=1, stderr=f"Throttled for account {ACCT}")
    assert run_main() == 2
    out = capsys.readouterr().out
    assert "cannot complete the check" in out
    assert ACCT not in out


def test_retries_wait_and_check_again(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    account.tagged = [TOPIC_ARN]
    sleeps: list[int] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    assert run_main("--retries", "3", "--wait", "7") == 1
    assert sleeps == [7, 7]


def test_a_profile_is_passed_to_the_cli(account: Account, cli: FakeCli) -> None:
    run_main("--profile", "p")
    assert all(c[-2:] == ["--profile", "p"] for c in cli.calls)


def test_the_check_only_makes_read_calls(account: Account, cli: FakeCli) -> None:
    account.tagged = [NAT_ARN]
    run_main()
    verbs = {c[2].split("-")[0] for c in cli.calls}
    assert verbs <= {"get", "describe", "list"}


def test_collect_reports_json_errors_as_exit_2(account: Account, cli: FakeCli) -> None:
    cli.on("resourcegroupstaggingapi get-resources", Reply("not json"))
    assert run_main() == 2


def test_no_aws_stdout_is_an_empty_answer(cli: FakeCli) -> None:
    cli.on("sts get-caller-identity", Reply(""))
    assert check.aws(["sts", "get-caller-identity"], None, "us-east-2") == {}


def test_project_name_rule() -> None:
    assert check.is_project_name("sm-useast2-oecalc-eks-app-dev", "oecalc", "-dev")
    assert check.is_project_name("/aws/eks/eksc-useast2-oecalc-dev/cluster", "oecalc", "-dev")
    assert not check.is_project_name("sm-useast2-oecalc-ecs-app-dev", "oecalc", "-dev")
    assert not check.is_project_name("sm-useast2-oecalc-eks-app-prod", "oecalc", "-dev")


# --------------------------------------------------------------------------- Destroy DEV workflow
WORKFLOW = REPO / ".github" / "workflows" / "destroy-dev.yml"


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return loaded


def steps(workflow: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    return {step["name"]: step for step in workflow["jobs"]["destroy"]["steps"]}


def test_workflow_is_manual_with_plan_as_default_and_a_typed_confirmation(workflow: dict[Any, Any]) -> None:
    inputs = workflow[True]["workflow_dispatch"]["inputs"]  # PyYAML reads the key `on` as True
    assert inputs["mode"]["default"] == "plan"
    assert inputs["mode"]["options"] == ["plan", "destroy"]
    assert set(workflow[True]) == {"workflow_dispatch"}
    validate = steps(workflow)["Validate the request"]
    assert '"$CONFIRM" != "$REPO_NAME"' in validate["run"]
    assert validate["env"]["REPO_NAME"] == "${{ github.event.repository.name }}"
    assert "refs/heads/develop" in validate["run"]


def test_destroy_step_requires_mode_destroy_and_plan_always_runs_first(workflow: dict[Any, Any]) -> None:
    named = steps(workflow)
    order = list(named)
    destroy = named["Destroy (CloudFormation)"]
    assert "inputs.mode == 'destroy'" in destroy["if"]
    assert "--mode destroy" in destroy["run"]
    plan = named["Plan the destruction (CloudFormation)"]
    assert "if" not in plan or "inputs.mode" not in plan["if"]
    assert "--mode plan" in plan["run"]
    assert order.index(plan["name"]) < order.index(destroy["name"])


def test_owner_guard_detect_runs_before_any_destruction(workflow: dict[Any, Any]) -> None:
    named = steps(workflow)
    assert "iac_owner_guard.py detect --env dev" in named["Detect the deployed owner"]["run"]
    order = list(named)
    assert order.index("Detect the deployed owner") < order.index("Plan the destruction (CloudFormation)")
    assert "== 'cloudformation'" in named["Destroy (CloudFormation)"]["if"]


def test_final_step_runs_the_leftover_check_with_the_repository_name(workflow: dict[Any, Any]) -> None:
    final = list(steps(workflow).values())[-1]
    assert final["name"] == "Verify nothing is left behind"
    assert final["if"] == "${{ inputs.mode == 'destroy' }}"
    assert 'scripts/post_destroy_check.py --repo-name "$REPO_NAME" --env dev' in final["run"]
    assert final["env"]["REPO_NAME"] == "${{ github.event.repository.name }}"


def test_inputs_of_the_leftover_check_are_validated_before_anything_is_deleted(workflow: dict[Any, Any]) -> None:
    named = steps(workflow)
    order = list(named)
    validate = named["Validate environment configuration"]
    assert order.index(validate["name"]) < order.index("Destroy (CloudFormation)")
    assert validate["env"]["ARGOCD_IDC_REGION"] == "${{ vars.ARGOCD_IDC_REGION }}"
    assert "ARGOCD_IDC_REGION' is not set" in validate["run"]
    assert "BaselineConnectionParameterName' is empty" in validate["run"]
    assert '"$MODE" = "destroy"' in validate["run"]


def test_the_post_destroy_step_states_that_exit_3_is_incomplete(workflow: dict[Any, Any]) -> None:
    final = list(steps(workflow).values())[-1]
    assert "INCOMPLETE (exit 3)" in final["run"]


def test_workflow_shares_the_deploy_concurrency_group_and_pins_actions_by_sha(workflow: dict[Any, Any]) -> None:
    job = workflow["jobs"]["destroy"]
    assert job["concurrency"] == {"group": "deploy-dev", "cancel-in-progress": False}
    assert job["environment"] == "dev"
    uses = [step["uses"] for step in job["steps"] if "uses" in step]
    assert uses
    for action in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), action


def test_workflow_depends_on_nothing_from_the_ecs_repository() -> None:
    text = WORKFLOW.read_text(encoding="utf-8").lower()
    assert "ecs" not in text.replace("secrets", "")
    assert "terragrunt" not in text


def ec2_arn(rest: str) -> str:
    return f"arn:aws:ec2:us-east-2:{ACCT}:{rest}"


def rds_arn(rest: str) -> str:
    return f"arn:aws:rds:us-east-2:{ACCT}:{rest}"


NOT_FOUND = Reply(returncode=254, stderr="An error occurred (InvalidInstanceID.NotFound)")


@pytest.mark.parametrize(
    ("rest", "key", "gone", "live"),
    [
        (
            "instance/i-1",
            "ec2 describe-instances",
            {"Reservations": [{"Instances": [{"State": {"Name": "terminated"}}]}]},
            {"Reservations": [{"Instances": [{"State": {"Name": "running"}}]}]},
        ),
        (
            "instance/i-1",
            "ec2 describe-instances",
            NOT_FOUND,
            {"Reservations": [{"Instances": [{"State": {"Name": "stopped"}}]}]},
        ),
        ("volume/vol-1", "ec2 describe-volumes", {"Volumes": []}, {"Volumes": [{"State": "available"}]}),
        ("volume/vol-1", "ec2 describe-volumes", NOT_FOUND, {"Volumes": [{"State": "in-use"}]}),
        (
            "volume/vol-1",
            "ec2 describe-volumes",
            {"Volumes": [{"State": "deleted"}]},
            {"Volumes": [{"State": "creating"}]},
        ),
        (
            "network-interface/eni-1",
            "ec2 describe-network-interfaces",
            NOT_FOUND,
            {"NetworkInterfaces": [{"Status": "in-use"}]},
        ),
        (
            "network-interface/eni-1",
            "ec2 describe-network-interfaces",
            {"NetworkInterfaces": []},
            {"NetworkInterfaces": [{}]},
        ),
        ("launch-template/lt-1", "ec2 describe-launch-templates", NOT_FOUND, {"LaunchTemplates": [{}]}),
        ("snapshot/snap-1", "ec2 describe-snapshots", NOT_FOUND, {"Snapshots": [{}]}),
        ("network-acl/acl-1", "ec2 describe-network-acls", {"NetworkAcls": []}, {"NetworkAcls": [{}]}),
    ],
)
def test_instances_volumes_and_interfaces_are_stale_only_when_gone(
    cli: FakeCli, rest: str, key: str, gone: Any, live: Any
) -> None:
    cli.on(key, gone)
    assert check.is_stale(ec2_arn(rest), None, "us-east-2") is True
    cli.on(key, live)
    assert check.is_stale(ec2_arn(rest), None, "us-east-2") is False


def test_a_describe_error_other_than_not_found_is_not_hidden(cli: FakeCli) -> None:
    cli.on("ec2 describe-instances", Reply(returncode=254, stderr="UnauthorizedOperation"))
    assert check.is_stale(ec2_arn("instance/i-1"), None, "us-east-2") is False


@pytest.mark.parametrize(
    ("rest", "key", "answer_key"),
    [
        ("db:rdsi-x", "rds describe-db-instances", "DBInstances"),
        ("cluster:c-x", "rds describe-db-clusters", "DBClusters"),
        ("subgrp:sg-x", "rds describe-db-subnet-groups", "DBSubnetGroups"),
        ("pg:pg-x", "rds describe-db-parameter-groups", "DBParameterGroups"),
        ("db-proxy:prx-x", "rds describe-db-proxies", "DBProxies"),
        ("snapshot:snap-x", "rds describe-db-snapshots", "DBSnapshots"),
    ],
)
def test_rds_kinds_are_stale_when_not_found_and_left_when_present(
    cli: FakeCli, rest: str, key: str, answer_key: str
) -> None:
    cli.on(key, Reply(returncode=254, stderr="An error occurred (DBInstanceNotFound)"))
    assert check.is_stale(rds_arn(rest), None, "us-east-2") is True
    cli.on(key, {answer_key: [{}]})
    assert check.is_stale(rds_arn(rest), None, "us-east-2") is False
    assert check.is_stale(rds_arn("unknown-kind:x"), None, "us-east-2") is False


def test_rds_target_group_is_stale_when_its_proxy_is_gone(cli: FakeCli) -> None:
    arn = rds_arn("target-group:prx-tg-1")
    cli.on("rds describe-db-proxies", {"DBProxies": []})
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("rds describe-db-proxies", {"DBProxies": [{"DBProxyName": "rdsp-x"}]})
    cli.on("rds describe-db-proxy-target-groups", Reply(returncode=254, stderr="DBProxyNotFoundFault"))
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("rds describe-db-proxy-target-groups", {"TargetGroups": [{"TargetGroupArn": arn}]})
    assert check.is_stale(arn, None, "us-east-2") is False
    cli.on("rds describe-db-proxy-target-groups", {"TargetGroups": [{"TargetGroupArn": "other"}]})
    assert check.is_stale(arn, None, "us-east-2") is True


def test_gone_instance_and_volume_do_not_count_in_the_report(account: Account, cli: FakeCli) -> None:
    account.tagged = [ec2_arn("instance/i-1"), ec2_arn("volume/vol-1"), rds_arn("target-group:prx-tg-1")]
    cli.on("ec2 describe-instances", NOT_FOUND)
    cli.on("ec2 describe-volumes", {"Volumes": []})
    cli.on("rds describe-db-proxies", {"DBProxies": []})
    assert run_main() == 0
    cli.on("ec2 describe-volumes", {"Volumes": [{"State": "available"}]})
    assert run_main() == 1


def test_the_proxy_log_group_is_reported_only_while_it_exists(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    name = "/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev"
    account.responses["logs describe-log-groups"] = {
        "logGroups": [{"logGroupName": name, "arn": f"arn:aws:logs:us-east-2:{ACCT}:log-group:{name}:*"}]
    }
    assert run_main() == 1
    assert f"log group: {name}" in capsys.readouterr().out
    account.responses["logs describe-log-groups"] = {"logGroups": []}
    assert run_main() == 0


# ---------------------------------------------------------------- spec 002 (I6.3): what the capability leaves
def test_the_capability_resources_are_reported_by_their_name_patterns(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["eks list-clusters"] = {"clusters": ["eksc-useast2-oecalc-dev", "eksc-useast2-other-dev"]}
    account.responses["eks list-capabilities"] = {
        "capabilities": [{"capabilityName": "ekscp-useast2-oecalc-argocd-dev"}]
    }
    account.responses["eks list-access-entries"] = {
        "accessEntries": [
            f"arn:aws:iam::{ACCT}:role/{CAPABILITY_ROLE}",
            f"arn:aws:iam::{ACCT}:role/another-role",
        ]
    }
    account.responses["iam list-roles"] = {"Roles": [{"RoleName": CAPABILITY_ROLE}]}
    account.responses["events list-rules"] = {
        "Rules": [{"Name": "evr-useast2-oecalc-eks-argocd-sync-dev"}, {"Name": "evr-useast2-oecalc-eks-other-dev"}]
    }
    account.responses["sqs list-queues"] = {
        "QueueUrls": [f"https://sqs.us-east-2.amazonaws.com/{ACCT}/sqs-useast2-oecalc-eks-argocd-events-dlq-dev"]
    }
    account.responses["cloudwatch describe-alarms"] = {
        "MetricAlarms": [{"AlarmName": "alrm-useast2-oecalc-eks-argocd-dlq-dev"}, {"AlarmName": "alm-other"}]
    }
    account.responses["sso-admin list-instances"] = {"Instances": [{"InstanceArn": "arn:aws:sso:::instance/ssoins-x"}]}
    account.responses["sso-admin list-applications"] = {
        "Applications": [{"Name": "ekscp-useast2-oecalc-argocd-dev"}, {"Name": "other-application"}]
    }
    assert run_main() == 1
    out = capsys.readouterr().out
    for expected in (
        "argo cd capability: ekscp-useast2-oecalc-argocd-dev",
        f"capability role: {CAPABILITY_ROLE}",
        "eventbridge rule: evr-useast2-oecalc-eks-argocd-sync-dev",
        "dead-letter queue: sqs-useast2-oecalc-eks-argocd-events-dlq-dev",
        "alarm: alrm-useast2-oecalc-eks-argocd-dlq-dev",
        f"access entry: role/{CAPABILITY_ROLE} (cluster eksc-useast2-oecalc-dev)",
        "identity center application: ekscp-useast2-oecalc-argocd-dev",
    ):
        assert expected in out, expected
    assert "another-role" not in out and "alm-other" not in out
    assert "other-application" not in out and "evr-useast2-oecalc-eks-other-dev" not in out
    assert "eksc-useast2-other-dev" not in out
    assert ACCT not in out


def test_a_clean_environment_reports_no_capability_leftover(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_main() == 0
    out = capsys.readouterr().out
    assert "LEFT OVER: 0" in out and "capability" not in out


def test_the_baseline_connection_is_expected_and_never_deleted(
    account: Account, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_main() == 0
    out = capsys.readouterr().out
    assert "Expected residues (not an error): 1" in out
    assert "baseline connection: present, kept on purpose and never deleted" in out
    assert CONNECTION_ARN not in out and "00000000-0000" not in out
    writes = [c for c in cli.calls if re.search(r"\b(delete|remove|update|put|create)-", " ".join(c))]
    assert writes == []


def test_a_missing_connection_parameter_or_connection_is_not_an_error(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["ssm get-parameter"] = Reply(returncode=254, stderr="ParameterNotFound")
    assert run_main() == 0
    assert "baseline connection" not in capsys.readouterr().out


def test_the_identity_center_region_is_used_for_its_calls(account: Account, cli: FakeCli) -> None:
    assert run_main("--idc-region", "us-east-1") == 0
    sso = [c for c in cli.calls if "sso-admin" in c]
    assert sso and all(c[c.index("--region") + 1] == "us-east-1" for c in sso)
    others = [c for c in cli.calls if "sso-admin" not in c]
    assert all(c[c.index("--region") + 1] == "us-east-2" for c in others)


def test_a_missing_permission_for_the_new_checks_is_reported_as_skipped(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["sso-admin list-instances"] = Reply(returncode=254, stderr="AccessDeniedException")
    account.responses["events list-rules"] = Reply(returncode=254, stderr="AccessDeniedException")
    assert run_main() == 3
    out = capsys.readouterr().out
    assert "SKIPPED" in out and "identity center" in out and "eventbridge rules" in out and "INCOMPLETE" in out


def test_empty_inputs_are_reported_instead_of_narrowing_the_check_silently(
    account: Account, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_main("--idc-region", "", "--connection-parameter", "", complete=False) == 3
    out = capsys.readouterr().out
    assert "identity center (no --idc-region" in out and "baseline connection (no --connection-parameter" in out
    assert not [c for c in cli.calls if "sso-admin" in c]


def test_a_clean_run_says_that_the_identity_center_match_is_provisional(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["sso-admin list-instances"] = {"Instances": [{"InstanceArn": "arn:aws:sso:::instance/ssoins-x"}]}
    account.responses["sso-admin list-applications"] = {"Applications": [{"Name": "a"}, {"Name": "b"}]}
    assert run_main() == 0
    out = capsys.readouterr().out
    assert "identity center applications scanned: 2, matched by an unverified name pattern only" in out


def test_the_capability_policy_is_not_listed_because_it_is_inline_in_the_role(account: Account, cli: FakeCli) -> None:
    assert run_main() == 0
    assert not [c for c in cli.calls if "list-policies" in c]


def test_every_printed_line_passes_the_redaction_filter(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.responses["events list-rules"] = {"Rules": [{"Name": "evr-oecalc-eks-argocd-123456789012-dev"}]}
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "123456789012" not in out and "<account>" in out
