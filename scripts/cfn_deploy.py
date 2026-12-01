"""CloudFormation (SAM) deployment driver of this repository.

It deploys the stacks of templates/stacks.json in order, with a change set guard: any Remove action, or
any replacement (Replacement True or Conditional) of a resource type that is not in the allowlist (empty
by default; --allow-replacement or CFN_ALLOW_REPLACEMENT), stops the deployment before the change set is
executed.

Commands:

    deploy   --env dev [--allow-replacement TYPE ...] [--through UNIT | --only UNIT] [--dry-run]
                                                        build and package SAM stacks, create, check and
                                                        execute change sets, print outputs and summary;
                                                        --through stops the list after that unit; --only
                                                        deploys that unit alone (the alarms stack, after the
                                                        calculator Application has created the load balancer);
                                                        --dry-run creates and checks the change sets with the
                                                        same guard but never executes them (the entry gate of
                                                        prod); the change sets are deleted afterwards
    output   --env dev --unit cluster --key ClusterName print one stack output
    destroy  --env dev --mode plan|destroy              list, or run the unregister builds (root, calculator,
                                                        autoscaler, platform, leftovers), wait for the load
                                                        balancer, remove the SSM registration, delete the argocd
                                                        stack and then the others in reverse order
    params   --env dev --unit scheduler                 print the parameters a stack would receive

Parameter values come from parameters/<env>.json (the only place with environment values). SUPPORT_EMAIL
fills SupportEmail, and CFN_PARAM_<Name> overrides any parameter (values that live in GitHub). The five
mandatory tags of parameters/<env>.json are applied as stack tags (CloudFormation propagates them to the
resources) and also fill the Tag* parameters of the scheduler stack.

A unit with "allowReplacement" (a list of resource types) in stacks.json may replace those types in its own
stack only; the global allowlist stays empty. "allowRemoval" works the same way for resources that the
change set removes (only the deploy unit has it, for the retired build-failed rule and its queue).

A unit with "onlyIf" in stacks.json is deployed only when the named parameter has the given value; destroy
removes every stack that exists, whatever the parameter says.

It writes to AWS only when run by the pipeline (deploy and destroy). Standard library plus the AWS and SAM
CLIs through subprocess.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from redaction import redact

REPO_ROOT = Path(__file__).resolve().parents[1]
STACKS_FILE = REPO_ROOT / "templates" / "stacks.json"
BUILD_DIR = REPO_ROOT / ".aws-sam"

ENV_OVERRIDES = {"SupportEmail": "SUPPORT_EMAIL"}
PARAMETER_PREFIX = "CFN_PARAM_"
HIDDEN_PARAMETERS = ("SupportEmail",)
TAG_PARAMETERS = {
    "TagTeamOwner": "team-owner",
    "TagProjectName": "project-name",
    "TagAppName": "app-name",
    "TagRepoName": "repo-name",
}
NO_CHANGES = (
    "didn't contain changes",
    "No updates are to be performed",
    "submitted information didn't contain",
)
# Resource types whose replacement (True or Conditional) the change set guard lets through. Empty on purpose:
# every entry would need a reason here, and the safe answer to a replacement is to stop and ask the owner.
REPLACEMENT_ALLOWED_TYPES: frozenset[str] = frozenset()
POLL_SECONDS = 15
CHANGE_SET_POLL_SECONDS = 5
STACK_TIMEOUT_SECONDS = 90 * 60
NAT_NOTE = (
    "After a deployment outside 08:00-22:00 (Panama time) the NAT gateway created by the deployment stays until "
    "the 22:00 schedule or the next schedule runs."
)
SHARED_RESOURCES_LINE = (
    "Next step in shared-resources: run Deploy DEV there so Route 53 reads the API backend registry again "
    "(the load balancer DNS name changes whenever the environment is recreated)."
)


CAPABILITY_TYPE = "AWS::EKS::Capability"
CAPABILITY_REPLACEMENT_PROCEDURE = (
    "The Argo CD capability would be replaced (a create-only property changed). CloudFormation deletes the old "
    "capability before it creates the new one: Argo CD is unavailable until the new one is ACTIVE (the workloads keep "
    "running). Procedure (design 8.7): 1. the owner approves the replacement; 2. delete the argocd stack; 3. deploy "
    "again: a preflight removes an access entry that the old capability role left behind, the stack is created and "
    "the environment is registered again."
)


class DeployError(Exception):
    """A stack could not be deployed or checked safely."""


# ---------------------------------------------------------------------------
# CLI helpers
# ---------------------------------------------------------------------------
def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    if check and completed.returncode != 0:
        raise DeployError(f"{' '.join(command[:3])} failed: {completed.stderr.strip()[:2000]}")
    return completed


def aws_json(args: list[str], *, check: bool = True) -> Any:
    completed = run(["aws", *args, "--output", "json"], check=check)
    if completed.returncode != 0:
        return None
    return json.loads(completed.stdout) if completed.stdout.strip() else {}


def load_stacks(env: str) -> list[dict[str, Any]]:
    data = json.loads(STACKS_FILE.read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = data["environments"][env]
    return entries


def limit_stacks(entries: list[dict[str, Any]], through: str | None, only: str | None = None) -> list[dict[str, Any]]:
    """The entries up to and including --through, or just the one named by --only (all when both are None)."""
    if only is not None:
        selected = [entry for entry in entries if entry["unit"] == only]
        if not selected:
            raise DeployError(f"unknown unit {only}: choose one of {', '.join(e['unit'] for e in entries)}")
        return selected
    if through is None:
        return entries
    units = [entry["unit"] for entry in entries]
    if through not in units:
        raise DeployError(f"unknown unit {through}: choose one of {', '.join(units)}")
    return entries[: units.index(through) + 1]


def load_parameters(env: str) -> dict[str, Any]:
    """parameters/<env>.json, refused when its EnvType is another environment (prod values never reach dev)."""
    config: dict[str, Any] = json.loads((REPO_ROOT / "parameters" / f"{env}.json").read_text(encoding="utf-8"))
    env_type = config.get("Parameters", {}).get("EnvType")
    if env_type != env:
        raise DeployError(f"parameters/{env}.json has EnvType '{env_type}': it must be '{env}'")
    return config


def unit_enabled(entry: dict[str, Any], config: dict[str, Any]) -> bool:
    """True unless the entry has an onlyIf condition that the parameter file does not meet."""
    condition = entry.get("onlyIf")
    if not condition:
        return True
    return str(config["Parameters"].get(condition["parameter"])) == str(condition["equals"])


def template_parameters(template: Path) -> dict[str, str | None]:
    """Parameter names of a template and their Default (None when there is none).

    The templates of this repository keep a fixed layout (two-space indentation), so the top-level
    Parameters block is read without a YAML library.
    """
    names: dict[str, str | None] = {}
    inside = False
    current: str | None = None
    for line in template.read_text(encoding="utf-8").splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("Parameters:")
            current = None
            continue
        if not inside:
            continue
        key = re.match(r"^  ([A-Za-z0-9]+):\s*$", line)
        if key:
            current = key.group(1)
            names[current] = None
            continue
        default = re.match(r'^    Default:\s*"?(.*?)"?\s*$', line)
        if default and current:
            names[current] = default.group(1)
    return names


def stack_parameters(env: str, template: Path) -> list[dict[str, str]]:
    config = load_parameters(env)
    values: dict[str, str] = {k: str(v) for k, v in config["Parameters"].items()}
    for parameter, tag in TAG_PARAMETERS.items():
        values[parameter] = config["Tags"][tag]
    for parameter, variable in ENV_OVERRIDES.items():
        if os.environ.get(variable) is not None:
            values[parameter] = os.environ[variable]
    declared = {name.lower(): name for name in template_parameters(template)} | {k.lower(): k for k in values}
    for variable, value in os.environ.items():
        if variable.upper().startswith(PARAMETER_PREFIX) and len(variable) > len(PARAMETER_PREFIX):
            name = variable[len(PARAMETER_PREFIX) :]
            values[declared.get(name.lower(), name)] = value  # Windows upper-cases variable names
    if SOURCE_BUCKET_PARAMETER in template_parameters(template) and SOURCE_BUCKET_PARAMETER not in values:
        values[SOURCE_BUCKET_PARAMETER] = sam_artifact_bucket()
    result: list[dict[str, str]] = []
    missing: list[str] = []
    for name, default in template_parameters(template).items():
        if name in values:
            result.append({"ParameterKey": name, "ParameterValue": values[name]})
        elif default is None:
            missing.append(name)
    if missing:
        raise DeployError(f"{template.name}: no value for parameters {missing}")
    return result


SAM_STACK = "aws-sam-cli-managed-default"
SAM_BUCKET_OUTPUT = "SourceBucket"
SOURCE_BUCKET_PARAMETER = "SourceBucketName"


def sam_artifact_bucket() -> str:
    """Name of the SAM managed artifact bucket (output of the SAM managed stack; its name carries no account id)."""
    if stack_status(SAM_STACK) is None:
        raise DeployError(
            f"stack {SAM_STACK} does not exist: it is created by the first `sam package` (resolve_s3), so deploy "
            "the SAM stacks (scheduler, rotation) first"
        )
    try:
        return stack_outputs(SAM_STACK)[SAM_BUCKET_OUTPUT]
    except KeyError:
        raise DeployError(f"stack {SAM_STACK} has no output {SAM_BUCKET_OUTPUT}") from None


def stack_status(stack: str) -> str | None:
    completed = run(
        ["aws", "cloudformation", "describe-stacks", "--stack-name", stack, "--output", "json"], check=False
    )
    if completed.returncode != 0:
        if "does not exist" in completed.stderr:
            return None
        raise DeployError(f"cannot describe stack {stack}: {completed.stderr.strip()}")
    return str(json.loads(completed.stdout)["Stacks"][0]["StackStatus"])


def stack_outputs(stack: str) -> dict[str, str]:
    data = aws_json(["cloudformation", "describe-stacks", "--stack-name", stack])
    return {o["OutputKey"]: o["OutputValue"] for o in data["Stacks"][0].get("Outputs", [])}


def print_failed_events(stack: str) -> None:
    data = aws_json(
        ["cloudformation", "describe-stack-events", "--stack-name", stack, "--max-items", "40"], check=False
    )
    for event in (data or {}).get("StackEvents", []):
        if event.get("ResourceStatus", "").endswith("_FAILED"):
            line = f"  {event['LogicalResourceId']} {event['ResourceStatus']}: {event.get('ResourceStatusReason', '')}"
            print(redact_account_ids(line))


def wait_stack(stack: str, expected: tuple[str, ...]) -> None:
    deadline = time.monotonic() + STACK_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = stack_status(stack)
        if status is None and "DELETE_COMPLETE" in expected:
            return
        if status and not status.endswith("_IN_PROGRESS"):
            if status in expected:
                return
            print_failed_events(stack)
            raise DeployError(f"stack {stack} ended in {status}")
        time.sleep(POLL_SECONDS)
    raise DeployError(f"timed out waiting for stack {stack}")


# ---------------------------------------------------------------------------
# Change set guard
# ---------------------------------------------------------------------------
def guard_changes(
    changes: list[dict[str, Any]],
    allowed_replacements: frozenset[str] = REPLACEMENT_ALLOWED_TYPES,
    allowed_removals: frozenset[str] = frozenset(),
) -> list[str]:
    """Return the violations of the change set guard (empty means safe to execute)."""
    violations: list[str] = []
    for change in changes:
        detail = change.get("ResourceChange", {})
        action = detail.get("Action")
        logical = detail.get("LogicalResourceId")
        resource_type = detail.get("ResourceType")
        replacement = detail.get("Replacement")
        if action == "Remove":
            if resource_type in allowed_removals:
                continue
            violations.append(f"Remove {resource_type} {logical}")
        elif replacement in ("True", "Conditional") and resource_type not in allowed_replacements:
            violations.append(f"Replace ({replacement}) {resource_type} {logical}")
    return violations


def describe_change_set(stack: str, name: str) -> dict[str, Any]:
    changes: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        args = ["cloudformation", "describe-change-set", "--stack-name", stack, "--change-set-name", name]
        if token:
            args += ["--next-token", token]
        page = aws_json(args)
        changes.extend(page.get("Changes", []))
        token = page.get("NextToken")
        if not token:
            page["Changes"] = changes
            result: dict[str, Any] = page
            return result


def wait_change_set(stack: str, name: str) -> dict[str, Any] | None:
    """Wait for the change set; None means it holds no changes."""
    while True:
        page = describe_change_set(stack, name)
        status = page.get("Status")
        if status == "CREATE_COMPLETE":
            return page
        if status == "FAILED":
            reason = page.get("StatusReason", "")
            if any(marker in reason for marker in NO_CHANGES):
                run(
                    [
                        "aws",
                        "cloudformation",
                        "delete-change-set",
                        "--stack-name",
                        stack,
                        "--change-set-name",
                        name,
                    ]
                )
                return None
            raise DeployError(f"change set of {stack} failed: {reason}")
        time.sleep(CHANGE_SET_POLL_SECONDS)


# ---------------------------------------------------------------------------
# Deploy
# ---------------------------------------------------------------------------
def prepare_template(env: str, entry: dict[str, Any]) -> Path:
    """Template file to deploy: SAM templates are built and packaged (code to the SAM bucket)."""
    template: Path = REPO_ROOT / entry["template"]
    if not entry.get("sam"):
        return template
    unit = entry["unit"]
    build_dir = BUILD_DIR / "build" / unit
    packaged = BUILD_DIR / "packaged" / f"{unit}.yaml"
    packaged.parent.mkdir(parents=True, exist_ok=True)
    common = ["--config-env", env, "--config-file", str(REPO_ROOT / "samconfig.toml")]
    run(["sam", "build", "--template-file", str(template), "--build-dir", str(build_dir), *common])
    run(
        [
            "sam",
            "package",
            "--template-file",
            str(build_dir / "template.yaml"),
            "--output-template-file",
            str(packaged),
            *common,
        ]
    )
    return packaged


def change_set_name(run_id: str, attempt: str, unit: str) -> str:
    """Unique per run and attempt, so a re-run of the same run id never collides with a kept change set."""
    safe = re.sub(r"[^A-Za-z0-9-]", "-", f"iac-{run_id}-{attempt}-{unit}")
    return safe[:128]


def capability_replaced(changes: list[dict[str, Any]]) -> bool:
    """True when the change set replaces the Argo CD capability (the guard stops on it with a procedure)."""
    return any(
        c.get("ResourceChange", {}).get("ResourceType") == CAPABILITY_TYPE
        and c.get("ResourceChange", {}).get("Replacement") in ("True", "Conditional")
        for c in changes
    )


def remove_leftover_access_entry(env: str) -> None:
    """Delete the access entry of the capability role that an earlier capability left behind (design 8.7).

    Idempotent: a missing cluster or a cluster without the entry is fine. Any other error (for example AccessDenied)
    stops the run with the redacted message, so a missing permission is not mistaken for "nothing to remove".
    """
    parameters = load_parameters(env)["Parameters"]
    role_name = f"iamr-{parameters['RegionCode']}-{parameters['Context']}-eks-argocd-{env}"
    cluster_stack = find_entry(env, "cluster")["stack"]
    if stack_status(cluster_stack) is None:
        print("No cluster stack: no leftover access entry to remove")
        return
    cluster = stack_outputs(cluster_stack).get("ClusterName", "")
    if not cluster:
        print("The cluster stack has no cluster name: no leftover access entry to remove")
        return
    listed = run(["aws", "eks", "list-access-entries", "--cluster-name", cluster, "--output", "json"], check=False)
    if listed.returncode != 0:
        if "ResourceNotFoundException" in listed.stderr:
            print("The cluster does not exist: no leftover access entry to remove")
            return
        raise DeployError(f"cannot list the access entries of the cluster: {redact(listed.stderr.strip())}")
    try:
        principals = [str(p) for p in json.loads(listed.stdout).get("accessEntries", [])]
    except (ValueError, AttributeError) as exc:
        raise DeployError("the list of access entries is not valid JSON") from exc
    leftovers = [p for p in principals if ":role/" in p and p.rsplit("/", 1)[-1] == role_name]
    if not leftovers:
        print("No leftover access entry of the capability role")
        return
    for principal in leftovers:
        done = run(
            ["aws", "eks", "delete-access-entry", "--cluster-name", cluster, "--principal-arn", principal], check=False
        )
        if done.returncode != 0 and "ResourceNotFoundException" not in done.stderr:
            raise DeployError(f"cannot remove the leftover access entry: {redact(done.stderr.strip())}")
    print(f"Removed {len(leftovers)} leftover access entry of the capability role {role_name}")


def deploy_stack(
    env: str, entry: dict[str, Any], run_id: str, attempt: str, allowed: frozenset[str], *, dry_run: bool = False
) -> bool:
    """Deploy one stack; returns True when the stack existed (an update). With dry_run nothing is executed."""
    stack = entry["stack"]
    allowed = allowed | frozenset(entry.get("allowReplacement", []))  # per unit, e.g. the stateless bastion
    print(f"::group::{stack}")
    status = stack_status(stack)
    if status == "ROLLBACK_COMPLETE" and dry_run:
        raise DeployError(f"stack {stack} is in ROLLBACK_COMPLETE: the deployment would delete and create it again")
    if status == "ROLLBACK_COMPLETE":
        # A failed CREATE: the stack holds no resources and can only be deleted before it is created again.
        print(f"{stack} is in ROLLBACK_COMPLETE (a failed create). Events that failed first:")
        print_failed_events(stack)
        run(["aws", "cloudformation", "delete-stack", "--stack-name", stack])
        wait_stack(stack, ("DELETE_COMPLETE",))  # a DELETE_FAILED prints its failed events and stops
        print(f"{stack}: rolled-back stack deleted, creating it again")
        status = None
    if status in ("ROLLBACK_FAILED", "DELETE_FAILED", "UPDATE_ROLLBACK_FAILED") or (status or "").endswith(
        "_IN_PROGRESS"
    ):
        raise DeployError(f"stack {stack} is in {status}: investigate it (read-only) before deploying again")
    change_set_type = "CREATE" if status in (None, "REVIEW_IN_PROGRESS") else "UPDATE"
    existed = change_set_type == "UPDATE"
    if entry["unit"] == "argocd" and change_set_type == "CREATE" and not dry_run:
        remove_leftover_access_entry(env)
    template = prepare_template(env, entry)
    parameters = stack_parameters(env, REPO_ROOT / entry["template"])
    tags = [{"Key": k, "Value": v} for k, v in load_parameters(env)["Tags"].items()]
    name = change_set_name(run_id, attempt, entry["unit"])
    with tempfile.TemporaryDirectory() as scratch:
        params_file = Path(scratch) / "parameters.json"
        tags_file = Path(scratch) / "tags.json"
        params_file.write_text(json.dumps(parameters), encoding="utf-8")
        tags_file.write_text(json.dumps(tags), encoding="utf-8")
        run(
            [
                "aws",
                "cloudformation",
                "create-change-set",
                "--stack-name",
                stack,
                "--change-set-name",
                name,
                "--change-set-type",
                change_set_type,
                "--template-body",
                f"file://{template}",
                "--parameters",
                f"file://{params_file}",
                "--tags",
                f"file://{tags_file}",
                "--capabilities",
                "CAPABILITY_IAM",
                "CAPABILITY_NAMED_IAM",
                "CAPABILITY_AUTO_EXPAND",
            ]
        )
    try:
        page = wait_change_set(stack, name)
    except DeployError:
        if dry_run:
            discard_dry_run_change_set(stack, name, existed)
        raise
    if page is None:
        print(f"{stack}: no changes")
    else:
        for change in page["Changes"]:
            d = change.get("ResourceChange", {})
            print(
                f"  {d.get('Action'):<7} {d.get('ResourceType'):<45} {d.get('LogicalResourceId')}"
                f" replacement={d.get('Replacement', '-')}"
            )
        violations = guard_changes(page["Changes"], allowed, frozenset(entry.get("allowRemoval", [])))
        if violations:
            for violation in violations:
                print(f"::error::Change set guard: {stack}: {violation}")
            if capability_replaced(page["Changes"]):
                print(f"::error::{CAPABILITY_REPLACEMENT_PROCEDURE}")
            if dry_run:
                discard_dry_run_change_set(stack, name, existed)
                raise DeployError(f"change set guard refused {stack} (dry run; the change set was deleted)")
            raise DeployError(f"change set guard refused {stack}; the change set {name} was left for review")
        if dry_run:
            discard_dry_run_change_set(stack, name, existed)
            print(f"{stack}: dry run, {len(page['Changes'])} changes pass the guard (nothing executed)")
            print("::endgroup::")
            return existed
        run(["aws", "cloudformation", "execute-change-set", "--stack-name", stack, "--change-set-name", name])
        wait_stack(stack, ("CREATE_COMPLETE", "UPDATE_COMPLETE"))
        print(f"{stack}: {change_set_type.lower()} complete")
    if dry_run:
        print("::endgroup::")
        return existed
    if env == "prod":
        run(
            [
                "aws",
                "cloudformation",
                "update-termination-protection",
                "--enable-termination-protection",
                "--stack-name",
                stack,
            ]
        )
    if entry["unit"] == "network":
        lock_default_security_group(env, stack)
    print("::endgroup::")
    return existed


def discard_dry_run_change_set(stack: str, name: str, existed: bool) -> None:
    """Remove what a dry run created: the change set, and the empty REVIEW_IN_PROGRESS stack of a new stack."""
    run(["aws", "cloudformation", "delete-change-set", "--stack-name", stack, "--change-set-name", name], check=False)
    if not existed and stack_status(stack) == "REVIEW_IN_PROGRESS":
        run(["aws", "cloudformation", "delete-stack", "--stack-name", stack], check=False)


def lock_default_security_group(env: str, stack: str) -> None:
    """Remove every rule of the VPC default security group and tag it.

    CloudFormation cannot manage the default group of a VPC (VPC-02), so the pipeline does it after the
    network stack. Idempotent.
    """
    group_id = stack_outputs(stack)["DefaultSecurityGroupId"]
    rules = aws_json(["ec2", "describe-security-group-rules", "--filters", f"Name=group-id,Values={group_id}"])
    ingress = [r["SecurityGroupRuleId"] for r in rules["SecurityGroupRules"] if not r["IsEgress"]]
    egress = [r["SecurityGroupRuleId"] for r in rules["SecurityGroupRules"] if r["IsEgress"]]
    if ingress:
        run(
            [
                "aws",
                "ec2",
                "revoke-security-group-ingress",
                "--group-id",
                group_id,
                "--security-group-rule-ids",
                *ingress,
            ]
        )
    if egress:
        run(
            [
                "aws",
                "ec2",
                "revoke-security-group-egress",
                "--group-id",
                group_id,
                "--security-group-rule-ids",
                *egress,
            ]
        )
    config = load_parameters(env)
    name = f"sgp-{config['Parameters']['RegionCode']}-{config['Parameters']['Context']}-eks-default-{env}"
    tags = [f"Key=Name,Value={name}"] + [f"Key={k},Value={v}" for k, v in config["Tags"].items()]
    run(["aws", "ec2", "create-tags", "--resources", group_id, "--tags", *tags])
    print(f"Default security group locked: {len(ingress)} ingress and {len(egress)} egress rules removed")


def summary_lines(env: str, outputs: dict[str, dict[str, str]]) -> list[str]:
    """Markdown summary of a deployment: outputs per stack and what the owner does in shared-resources."""
    lines = [f"### Deployment of {env}", ""]
    for stack, values in outputs.items():
        lines.append(f"- `{stack}`")
        lines.extend(f"  - {key}: {value}" for key, value in sorted(values.items()))
    lines.extend(["", "What the owner does next:", f"- {SHARED_RESOURCES_LINE}", f"- {NAT_NOTE}"])
    return lines


def command_deploy(args: argparse.Namespace) -> int:
    if args.only and args.through:
        raise DeployError("use --through or --only, not both")
    config = load_parameters(args.env)  # fails before any change set when the file belongs to another environment
    run_id = os.environ.get("GITHUB_RUN_ID", str(int(time.time())))
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    allowed = allowed_replacements(args.allow_replacement)
    outputs: dict[str, dict[str, str]] = {}
    pending_create = False  # dry run: an earlier stack does not exist, so later ones cannot be fully evaluated
    for entry in limit_stacks(load_stacks(args.env), args.through, args.only):
        if not unit_enabled(entry, config):
            print(f"{entry['stack']}: skipped ({entry['onlyIf']['parameter']} is not {entry['onlyIf']['equals']})")
            continue
        if args.dry_run:
            try:
                existed = deploy_stack(args.env, entry, run_id, attempt, allowed, dry_run=True)
            except DeployError as exc:
                if not pending_create or "change set guard refused" in str(exc):
                    raise
                print(
                    f"::warning::{entry['stack']}: not evaluated in the dry run, it depends on a stack to create: "
                    f"{redact(str(exc))}"
                )
                continue
            pending_create = pending_create or not existed
            continue
        deploy_stack(args.env, entry, run_id, attempt, allowed)
        outputs[entry["stack"]] = stack_outputs(entry["stack"])
        if entry["unit"] == "scheduler" and args.env == "dev":
            # Also after a change set without changes: without this, egress is missing until the next 08:00.
            nat_up(entry["stack"])
    if args.dry_run:
        print("Dry run finished: every evaluated change set passed the guard. Nothing was executed.")
        write_step_summary([f"### Dry run of {args.env}", "", "Every evaluated change set passed the guard."])
        return 0
    summary = summary_lines(args.env, outputs)
    print_redacted(summary)
    write_step_summary(summary)
    return 0


def allowed_replacements(cli_values: list[str] | None) -> frozenset[str]:
    """Allowlist of resource types whose replacement may proceed: empty unless the caller names types."""
    values = set(REPLACEMENT_ALLOWED_TYPES) | set(cli_values or [])
    values |= {v.strip() for v in os.environ.get("CFN_ALLOW_REPLACEMENT", "").split(",") if v.strip()}
    return frozenset(values)


def print_redacted(lines: list[str]) -> None:
    """Print lines of state (stack outputs include role and secret ARNs) through the shared filter."""
    print(redact("\n".join(lines)))


def redact_account_ids(text: str) -> str:
    """Redact account ids, ARNs and repository addresses with the shared filter (scripts/redaction.py)."""
    return redact(text)


def write_step_summary(lines: list[str]) -> None:
    """Append to the job summary, which the runner does not mask: account ids are redacted first."""
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(redact_account_ids("\n".join(lines)) + "\n")


# ---------------------------------------------------------------------------
# Destroy (dev only)
# ---------------------------------------------------------------------------
def belongs_to_project(name: str, context: str) -> bool:
    """Names of this project's buckets and repositories carry <context>-eks (naming convention)."""
    return f"-{context}-eks-" in name


def empty_bucket(bucket: str) -> int:
    """Delete every object version and delete marker of a versioned bucket (dev teardown only)."""
    removed = 0
    while True:
        page = aws_json(["s3api", "list-object-versions", "--bucket", bucket, "--max-items", "1000"], check=False)
        if page is None:
            return removed
        objects = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for kind in ("Versions", "DeleteMarkers")
            for item in page.get(kind) or []
        ]
        if not objects:
            return removed
        with tempfile.TemporaryDirectory() as scratch:
            batch = Path(scratch) / "delete.json"
            batch.write_text(json.dumps({"Objects": objects, "Quiet": True}), encoding="utf-8")
            result = aws_json(["s3api", "delete-objects", "--bucket", bucket, "--delete", f"file://{batch}"])
        # Quiet mode returns only failures: any entry stops the job instead of looping until the timeout.
        errors = (result or {}).get("Errors") or []
        if errors:
            sample = "; ".join(f"{e.get('Key')}: {e.get('Code')} {e.get('Message', '')}".strip() for e in errors[:5])
            raise DeployError(f"cannot empty bucket {bucket}: {len(errors)} objects not deleted ({sample})")
        removed += len(objects)


def invoke_nat_scheduler(stack: str, action: str, *, force: bool = False) -> None:
    """Invoke the scheduler function with action up or down and wait for it (both are idempotent)."""
    function = stack_outputs(stack)["FunctionName"]
    with tempfile.TemporaryDirectory() as scratch:
        response = Path(scratch) / "response.json"
        completed = run(
            [
                "aws",
                "lambda",
                "invoke",
                "--function-name",
                function,
                "--payload",
                json.dumps(
                    {"action": action, "wait": True, **({"force": True} if force else {})}, separators=(",", ":")
                ),
                "--cli-binary-format",
                "raw-in-base64-out",
                "--cli-read-timeout",
                "900",
                "--query",
                "FunctionError",
                "--output",
                "text",
                str(response),
            ]
        )
    if completed.stdout.strip() != "None":
        raise DeployError(f"the scheduler function failed with action {action} ({completed.stdout.strip()})")


def nat_down(stack: str) -> None:
    """Remove the NAT gateway and wait until it is deleted. Succeeds when there is no NAT gateway."""
    invoke_nat_scheduler(stack, "down", force=True)  # ignores the keep-up parameter
    print("NAT gateway removed or already absent (scheduler invoked with action down)")


def nat_up(stack: str) -> None:
    """Create the NAT gateway and the private default route now, so egress works right after a deployment."""
    invoke_nat_scheduler(stack, "up")
    print("NAT gateway exists and the private default route points to it; the 22:00 schedule will still remove it.")


def stack_resources(stack: str) -> list[dict[str, Any]]:
    data = aws_json(["cloudformation", "list-stack-resources", "--stack-name", stack])
    return [r for r in data.get("StackResourceSummaries", []) if r.get("ResourceStatus") != "DELETE_COMPLETE"]


def processed_template(stack: str) -> dict[str, Any]:
    """Deployed template after the transforms (DeletionPolicy and EmptyOnDelete per logical ID); {} if unreadable."""
    data = aws_json(
        ["cloudformation", "get-template", "--stack-name", stack, "--template-stage", "Processed"],
        check=False,
    )
    body = (data or {}).get("TemplateBody")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return {}
    return body if isinstance(body, dict) else {}


def termination_protection(stack: str) -> bool:
    data = aws_json(["cloudformation", "describe-stacks", "--stack-name", stack])
    return bool(data["Stacks"][0].get("EnableTerminationProtection"))


def bucket_has_objects(bucket: str) -> bool:
    page = aws_json(["s3api", "list-object-versions", "--bucket", bucket, "--max-items", "1"], check=False)
    return bool(page and (page.get("Versions") or page.get("DeleteMarkers")))


def repository_has_images(repository: str) -> bool:
    page = aws_json(["ecr", "list-images", "--repository-name", repository, "--max-items", "1"], check=False)
    return bool(page and page.get("imageIds"))


def empty_on_delete(template: dict[str, Any], logical_id: str) -> bool:
    value = template.get("Resources", {}).get(logical_id, {}).get("Properties", {}).get("EmptyOnDelete")
    return value is True or str(value).lower() == "true"


def empty_repository(repository: str) -> int:
    """Delete every image of one repository (only when EmptyOnDelete is not set on it)."""
    removed = 0
    while True:
        page = aws_json(["ecr", "list-images", "--repository-name", repository, "--max-items", "100"], check=False)
        ids = (page or {}).get("imageIds") or []
        if not ids:
            return removed
        with tempfile.TemporaryDirectory() as scratch:
            batch = Path(scratch) / "images.json"
            batch.write_text(json.dumps(ids), encoding="utf-8")
            run(
                [
                    "aws",
                    "ecr",
                    "batch-delete-image",
                    "--repository-name",
                    repository,
                    "--image-ids",
                    f"file://{batch}",
                ]
            )
        removed += len(ids)


def plan_stack(entry: dict[str, Any], status: str) -> list[str]:
    """Markdown lines: status, resources, what would be retained and what blocks a delete."""
    stack = entry["stack"]
    resources = stack_resources(stack)
    template = processed_template(stack)
    definitions = template.get("Resources", {})
    lines = [f"- `{stack}` ({status}): {len(resources)} resources"]
    lines.extend(f"  - {r['ResourceType']} {r['LogicalResourceId']}" for r in resources)
    retained = [
        f"{r['LogicalResourceId']} ({definitions.get(r['LogicalResourceId'], {}).get('DeletionPolicy')})"
        for r in resources
        if definitions.get(r["LogicalResourceId"], {}).get("DeletionPolicy")
        in ("Retain", "RetainExceptOnCreate", "Snapshot")
    ]
    if template:
        lines.append(f"  - Retained on delete: {', '.join(retained) if retained else 'nothing'}")
    else:
        lines.append("  - Retained on delete: unknown (processed template not readable)")
    blockers: list[str] = []
    if termination_protection(stack):
        blockers.append("termination protection (turned off by destroy, dev only)")
    for r in resources:
        physical = r.get("PhysicalResourceId", "")
        if r["ResourceType"] == "AWS::S3::Bucket" and physical and bucket_has_objects(physical):
            blockers.append(f"bucket {physical} is not empty (emptied by destroy, all versions)")
        if r["ResourceType"] == "AWS::ECR::Repository" and physical and repository_has_images(physical):
            how = "EmptyOnDelete" if empty_on_delete(template, r["LogicalResourceId"]) else "emptied by destroy"
            blockers.append(f"repository {physical} holds images ({how})")
    lines.append(f"  - Blocks a delete: {'; '.join(blockers) if blockers else 'nothing'}")
    return lines


USABLE_STATUSES = ("CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "IMPORT_COMPLETE")
# Tag keys the AWS Load Balancer Controller puts on the load balancers, target groups and security groups it creates
# (the value is the cluster name).
CONTROLLER_TAG_KEYS = ("elbv2.k8s.aws/cluster", "ingress.k8s.aws/cluster")
# One CodeBuild start for each step of scripts/argocd_unregister.sh, in the order of the destroy (spec 002, I6.2)
UNREGISTER_STEPS = ("root", "calculator", "autoscaler", "platform", "leftovers")
CONTROLLER_WAIT_SECONDS = 20 * 60
CONTROLLER_POLL_SECONDS = 20
TAG_BATCH = 20  # describe-tags accepts at most 20 ARNs

Present = dict[str, tuple[dict[str, Any], str]]


def unit_usable(present: Present, unit: str) -> bool:
    """True when the stack of the unit exists in a state where its resources can be used."""
    return unit in present and present[unit][1] in USABLE_STATUSES


def cluster_name(present: Present) -> str | None:
    if not unit_usable(present, "cluster"):
        return None
    return stack_outputs(present["cluster"][0]["stack"]).get("ClusterName")


def vpc_id(present: Present) -> str | None:
    if not unit_usable(present, "network"):
        return None
    return stack_outputs(present["network"][0]["stack"]).get("VpcId")


def is_controller_tag(tags: list[dict[str, str]], cluster: str | None) -> bool:
    return any(t.get("Key") in CONTROLLER_TAG_KEYS and (not cluster or t.get("Value") == cluster) for t in tags)


def tagged_elb_names(kind: str, vpc: str, cluster: str | None) -> list[str]:
    """Names of the load balancers or target groups of the VPC that carry the controller tag (read-only)."""
    if kind == "load balancer":
        listing, list_key, arn_key, name_key = (
            "describe-load-balancers",
            "LoadBalancers",
            "LoadBalancerArn",
            "LoadBalancerName",
        )
    else:
        listing, list_key, arn_key, name_key = (
            "describe-target-groups",
            "TargetGroups",
            "TargetGroupArn",
            "TargetGroupName",
        )
    items = [i for i in (aws_json(["elbv2", listing]) or {}).get(list_key, []) if i.get("VpcId") == vpc]
    names = {i[arn_key]: i[name_key] for i in items}
    arns = list(names)
    found: list[str] = []
    for first in range(0, len(arns), TAG_BATCH):
        described = aws_json(["elbv2", "describe-tags", "--resource-arns", *arns[first : first + TAG_BATCH]]) or {}
        for description in described.get("TagDescriptions", []):
            if is_controller_tag(description.get("Tags", []), cluster):
                found.append(f"{kind} {names.get(description['ResourceArn'], '?')}")
    return found


def controller_resources(vpc: str, cluster: str | None) -> list[str]:
    """Load balancers, target groups and security groups the controller created in the VPC (read-only)."""
    found = tagged_elb_names("load balancer", vpc, cluster) + tagged_elb_names("target group", vpc, cluster)
    groups = aws_json(
        [
            "ec2",
            "describe-security-groups",
            "--filters",
            f"Name=vpc-id,Values={vpc}",
            f"Name=tag-key,Values={','.join(CONTROLLER_TAG_KEYS)}",
        ]
    )
    for group in (groups or {}).get("SecurityGroups", []):
        if is_controller_tag(group.get("Tags", []), cluster):
            found.append(f"security group {group['GroupId']} ({group.get('GroupName', '')})")
    return found


def wait_controller_resources(vpc: str, cluster: str | None) -> None:
    """Wait until the controller-created load balancers, target groups and security groups are gone."""
    deadline = time.monotonic() + CONTROLLER_WAIT_SECONDS
    while True:
        found = controller_resources(vpc, cluster)
        if not found:
            print("No load balancer, target group or controller security group is left in the VPC")
            return
        if time.monotonic() >= deadline:
            raise DeployError(
                f"timed out after {CONTROLLER_WAIT_SECONDS // 60} minutes: the controller did not remove "
                f"{'; '.join(found)}. The network stack cannot be deleted while they exist. Check the controller "
                "logs, delete them by hand if the controller is gone, then run the destroy again."
            )
        print(f"Waiting for the controller to remove: {'; '.join(found)}")
        time.sleep(CONTROLLER_POLL_SECONDS)


def start_unregister_build(env: str, step: str) -> None:
    """Run the deployment build project with DEPLOY_COMMAND=unregister for one step (the script waits for it)."""
    script = REPO_ROOT / "scripts" / "run_deploy_build.py"
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(script), "run", "--env", env, "--command", "unregister", "--step", step], check=False
    )
    if completed.returncode != 0:
        raise DeployError(
            f"the unregister build of {step} failed: Argo CD, the controller or the release may still be installed"
        )


def uninstall_plan(present: Present, env: str, config: dict[str, Any]) -> list[str]:
    """Markdown lines of what the destroy does before the stacks (read-only)."""
    parameters = config["Parameters"]
    capability = f"ekscp-{parameters['RegionCode']}-{parameters['Context']}-argocd-{env}"
    lines = ["#### Before the stacks: unregister and waits"]
    if unit_usable(present, "cluster") and unit_usable(present, "deploy"):
        nat = (
            "the NAT gateway is recreated first with the scheduler function if it is down (the build downloads "
            "kubectl and helm) and removed again with the scheduler stack"
            if unit_usable(present, "scheduler")
            else "no scheduler stack: the network is used as it is"
        )
        lines.append(
            f"- Builds in unregister mode will run, one for each step ({', '.join(UNREGISTER_STEPS)}), each one "
            f"only after the previous one succeeded; {nat}"
        )
        lines.extend(
            [
                f"- root Application root-eks-{env} (deleted without cascade)",
                "- Application calculator (with cascade; waits for the workloads, the load balancer and the target "
                "groups)",
                "- Cluster Autoscaler release cluster-autoscaler (the endpoint is private, so the runner cannot "
                "list it; the build skips an absent one)",
                "- Application platform (the AWS Load Balancer Controller)",
                "- AppProjects, the cluster Secret and the cluster RBAC that the registration applied, and the "
                "namespaces calculator and aws-load-balancer-controller",
            ]
        )
    else:
        lines.append("- No usable cluster and deployment stack: no build, no NAT gateway is recreated")
    if "argocd" in present:
        lines.extend(
            [
                f"- Argo CD capability {capability} and the argocd stack: the capability role, EventBridge rule, "
                "dead-letter queue and alarm of that stack",
                "- access entry of the capability role (reported by the leftover check if the capability keeps it)",
                "- Identity Center application created by the capability (reported by the leftover check if it stays)",
            ]
        )
    else:
        lines.append("- No argocd stack: no capability, role, rule, queue or alarm to remove")
    lines.append("- The configuration repository and the baseline connection are never touched")
    vpc = vpc_id(present)
    if vpc:
        found = controller_resources(vpc, cluster_name(present))
        lines.append(f"- Controller resources in the VPC now: {'; '.join(found) if found else 'none'}")
    else:
        lines.append("- No network stack: nothing to wait for")
    lines.append("- SSM parameters removed: the dns-name and hosted-zone-id of the API backend registration")
    return lines


def unregister_cluster(env: str, present: Present) -> None:
    """Remove Argo CD's Applications, the autoscaler and the registration through the build project, then wait.

    The builds run only when the cluster and the deployment stack are usable, one start per step, and the first
    failure stops the destroy. The NAT gateway is recreated only for the builds (the scheduler stack removes it again
    when it is deleted); with no build nothing is recreated.
    """
    vpc = vpc_id(present)
    if unit_usable(present, "cluster") and unit_usable(present, "deploy"):
        nat_raised = unit_usable(present, "scheduler")
        if nat_raised:
            nat_up(present["scheduler"][0]["stack"])
        try:
            for step in UNREGISTER_STEPS:
                print(f"Unregister step: {step}")
                start_unregister_build(env, step)
                if step == "calculator" and vpc:
                    # The load balancer must be gone while the controller still runs and can remove what is left
                    wait_controller_resources(vpc, cluster_name(present))
        except DeployError as exc:
            if nat_raised:
                raise DeployError(
                    f"{exc} The NAT gateway recreated for the builds stays up (about 1 USD per day) until the destroy "
                    "runs again or the scheduler stack is deleted."
                ) from exc
            raise
    else:
        print("No usable cluster and deployment stack: nothing to unregister, the NAT gateway is not touched")
    if vpc:
        wait_controller_resources(vpc, cluster_name(present))


def remove_registration(context: str, env: str) -> None:
    """Remove the API backend parameters of the shared edge (scripts/destroy_registry.sh; absent ones are fine)."""
    completed = subprocess.run(  # noqa: S603
        ["bash", "scripts/destroy_registry.sh"],  # noqa: S607
        cwd=REPO_ROOT,
        env={**os.environ, "ENV_TYPE": env, "CONTEXT": context},
        capture_output=True,
        text=True,
        check=False,
    )
    print(completed.stdout.strip())
    if completed.returncode != 0:
        raise DeployError(f"cannot remove the API backend registration: {completed.stderr.strip()[:500]}")


def proxy_log_group_name(config: dict[str, Any], env: str) -> str:
    """Log group that RDS Proxy creates for the proxy of this project and environment (exact name)."""
    p = config["Parameters"]
    return f"/aws/rds/proxy/rdsp-{p['RegionCode']}-{p['Context']}-eks-{env}"


def remove_proxy_log_group(config: dict[str, Any], env: str) -> None:
    """Delete the RDS Proxy log group when it survived the stacks. Exact name only, never a prefix match."""
    name = proxy_log_group_name(config, env)
    found = aws_json(["logs", "describe-log-groups", "--log-group-name-prefix", name], check=False) or {}
    if not any(group.get("logGroupName") == name for group in found.get("logGroups", [])):
        print(f"Log group {name}: not present, nothing to delete")
        return
    run(["aws", "logs", "delete-log-group", "--log-group-name", name])
    print(f"Log group {name}: deleted (residue of the RDS proxy that CloudFormation did not own)")


def destroy_stack(entry: dict[str, Any], context: str) -> None:
    stack = entry["stack"]
    print(f"::group::Delete {stack}")
    if termination_protection(stack):
        run(
            [
                "aws",
                "cloudformation",
                "update-termination-protection",
                "--no-enable-termination-protection",
                "--stack-name",
                stack,
            ]
        )
        print("Termination protection turned off (dev)")
    if entry["unit"] == "scheduler":
        nat_down(stack)
    resources = stack_resources(stack)
    template = processed_template(stack)
    for r in resources:
        physical = r.get("PhysicalResourceId", "")
        if not physical or r["ResourceType"] not in ("AWS::S3::Bucket", "AWS::ECR::Repository"):
            continue
        # Only the buckets and repositories of THIS stack (list-stack-resources) and of this project's naming.
        if not belongs_to_project(physical, context):
            raise DeployError(f"{physical} in {stack} does not carry '-{context}-eks-' in its name: not emptied")
        if r["ResourceType"] == "AWS::S3::Bucket":
            print(f"Emptied {physical}: {empty_bucket(physical)} object versions and delete markers removed")
        elif not empty_on_delete(template, r["LogicalResourceId"]):
            print(f"Emptied {physical}: {empty_repository(physical)} images removed")
    run(["aws", "cloudformation", "delete-stack", "--stack-name", stack])
    wait_stack(stack, ("DELETE_COMPLETE",))
    print(f"{stack}: deleted")
    print("::endgroup::")


def command_destroy(args: argparse.Namespace) -> int:
    if args.env != "dev":
        raise DeployError("destroy is only supported for dev")
    config = load_parameters(args.env)  # EnvType of the parameter file must be the environment being destroyed
    entries = load_stacks(args.env)
    present = [(entry, stack_status(entry["stack"])) for entry in reversed(entries)]
    present = [(entry, status) for entry, status in present if status is not None]
    by_unit: Present = {entry["unit"]: (entry, status or "") for entry, status in present}
    summary = [
        "### Destroy DEV with CloudFormation",
        "",
        f"Stacks present (reverse deploy order): {len(present)}",
        "",
    ]
    for entry, status in present:
        summary.extend(plan_stack(entry, status or ""))
    if not present:
        summary.append("Nothing is deployed: nothing to destroy.")
    else:
        summary.extend(["", *uninstall_plan(by_unit, args.env, config)])
    print("\n".join(summary))
    write_step_summary(summary)
    if args.mode != "destroy":
        print("Nothing was deleted (mode plan).")
        return 0
    if present:
        unregister_cluster(args.env, by_unit)
    remove_registration(config["Parameters"]["Context"], args.env)  # after the load balancer is gone
    if present:
        # The argocd stack first (the capability lives on the cluster), then the others in reverse deploy order
        ordered = sorted(present, key=lambda item: item[0]["unit"] != "argocd")
        for entry, _ in ordered:
            destroy_stack(entry, config["Parameters"]["Context"])
    remove_proxy_log_group(config, args.env)  # safeguard: only after every stack of this repository is gone
    return 0


# ---------------------------------------------------------------------------
# Read-only helpers
# ---------------------------------------------------------------------------
def find_entry(env: str, unit: str) -> dict[str, Any]:
    for entry in load_stacks(env):
        if entry["unit"] == unit:
            return entry
    raise DeployError(f"unknown unit {unit}")


def command_output(args: argparse.Namespace) -> int:
    """Print one stack output as it is: NOT redacted on purpose.

    The workflows capture the value with command substitution and use it (registry login, queue URL), so a redacted
    value would break them; every caller runs `::add-mask::` on the captured value before using it.
    """
    print(stack_outputs(find_entry(args.env, args.unit)["stack"])[args.key])
    return 0


def command_params(args: argparse.Namespace) -> int:
    entry = find_entry(args.env, args.unit)
    lines = [
        f"{item['ParameterKey']}={'***' if item['ParameterKey'] in HIDDEN_PARAMETERS else item['ParameterValue']}"
        for item in stack_parameters(args.env, REPO_ROOT / entry["template"])
    ]
    print_redacted(lines)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    deploy = sub.add_parser("deploy")
    deploy.add_argument("--env", required=True, choices=["dev", "prod"])
    deploy.add_argument(
        "--allow-replacement",
        action="append",
        metavar="TYPE",
        help="resource type whose replacement may proceed (repeatable; empty by default)",
    )
    deploy.add_argument(
        "--through",
        metavar="UNIT",
        default=None,
        help="deploy the units of stacks.json in order up to and including UNIT (default: all)",
    )
    deploy.add_argument(
        "--only",
        metavar="UNIT",
        default=None,
        help="deploy only this unit of stacks.json (not together with --through)",
    )
    deploy.add_argument(
        "--dry-run",
        action="store_true",
        help="create and check the change sets with the guard but never execute them (they are deleted afterwards)",
    )
    deploy.set_defaults(handler=command_deploy)
    destroy = sub.add_parser("destroy")
    destroy.add_argument("--env", required=True, choices=["dev"])
    destroy.add_argument("--mode", required=True, choices=["plan", "destroy"])
    destroy.set_defaults(handler=command_destroy)
    output = sub.add_parser("output")
    output.add_argument("--env", required=True, choices=["dev", "prod"])
    output.add_argument("--unit", required=True)
    output.add_argument("--key", required=True)
    output.set_defaults(handler=command_output)
    params = sub.add_parser("params")
    params.add_argument("--env", required=True, choices=["dev", "prod"])
    params.add_argument("--unit", required=True)
    params.set_defaults(handler=command_params)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except DeployError as exc:
        print(f"::error::{redact(str(exc))}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
