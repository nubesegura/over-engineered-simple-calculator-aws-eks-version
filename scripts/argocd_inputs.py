"""Check the Argo CD inputs of a deployment before anything is created (spec 002, I5.3, requirement 1.4).

    python scripts/argocd_inputs.py check --env dev
    python scripts/argocd_inputs.py resolve --env dev --github-env "$GITHUB_ENV"

`check` reads only the environment of the step and `parameters/<env>.json`. It fails naming the first missing variable
or secret (never a value) and refuses a value of the wrong format. The inputs, as GitHub environment values:

    ARGOCD_IDC_INSTANCE_ARN                      secret (IAM Identity Center instance; secrets are masked in step logs)
    ARGOCD_IDC_REGION                            variable (Region of that instance)
    ARGOCD_ADMIN_IDENTITY_ID                     secret (the identity mapped to the ADMIN role of Argo CD)
    GITOPS_APP_ID                                variable (GitHub App that writes the configuration repository)
    GITOPS_APP_PRIVATE_KEY_SET                   "true" when the secret GITOPS_APP_PRIVATE_KEY exists (the key itself
                                                 never reaches this script); not required when DRY_RUN is "true"
                                                 (a dry run records nothing and does not receive the key)
    ARGOCD_CONNECTION_ARN                        optional fallback secret (the ARN holds an account id);
                                                 by default the connection ARN is read from
                                                 the baseline SSM parameter named by BaselineConnectionParameterName
    WafAclParameterName (parameters/prod.json)   required in prod

`resolve` needs AWS credentials: it reads the baseline parameter (or takes the fallback), format-checks the connection
ARN without printing it, masks it and appends CFN_PARAM_CodeConnectionArn to the GitHub environment file for the stack
step. Nothing it prints holds a value.

Standard library plus the AWS CLI (through cfn_deploy.run).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

import cfn_deploy as cfn

IDC_INSTANCE_ARN = re.compile(r"arn:aws[a-z-]*:sso:::instance/(sso)?ins-[a-zA-Z0-9.-]{16}")
REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]")
IDENTITY_ID = re.compile(r"[0-9a-fA-F-]{36,47}")
APP_ID = re.compile(r"[0-9]{1,20}")
CONNECTION_ARN = re.compile(
    r"arn:aws[a-z-]*:(codeconnections|codestar-connections):[a-z0-9-]+:[0-9]{12}:connection/[0-9a-f-]{36}"
)
SSM_NAME = re.compile(r"/[A-Za-z0-9_./-]{1,1000}")
# (name, kind, format) in the order in which a missing one is reported
INPUTS = (
    ("ARGOCD_IDC_INSTANCE_ARN", "Secret", IDC_INSTANCE_ARN),
    ("ARGOCD_IDC_REGION", "Variable", REGION),
    ("ARGOCD_ADMIN_IDENTITY_ID", "Secret", IDENTITY_ID),
    ("GITOPS_APP_ID", "Variable", APP_ID),
)
KEY_FLAG = "GITOPS_APP_PRIVATE_KEY_SET"
FALLBACK = "ARGOCD_CONNECTION_ARN"


def _missing(name: str, kind: str, env: str) -> cfn.DeployError:
    return cfn.DeployError(f"{kind} '{name}' is not set in the '{env}' GitHub environment")


def check(env: str, environ: Mapping[str, str] | None = None) -> None:
    """Fail on the first missing input or a value of the wrong format; print nothing that holds a value."""
    source = os.environ if environ is None else environ
    config = cfn.load_parameters(env)["Parameters"]
    for name, kind, pattern in INPUTS:
        value = source.get(name, "").strip()
        if not value:
            raise _missing(name, kind, env)
        if not pattern.fullmatch(value):
            raise cfn.DeployError(f"{kind} '{name}' does not have the expected format")
    if source.get("DRY_RUN", "") != "true" and source.get(KEY_FLAG, "") != "true":
        raise _missing("GITOPS_APP_PRIVATE_KEY", "Secret", env)
    fallback = source.get(FALLBACK, "").strip()
    if fallback:
        if not CONNECTION_ARN.fullmatch(fallback):
            raise cfn.DeployError(f"Secret '{FALLBACK}' does not have the expected format")
    elif not SSM_NAME.fullmatch(str(config.get("BaselineConnectionParameterName", ""))):
        raise cfn.DeployError(
            f"BaselineConnectionParameterName in parameters/{env}.json is not an SSM parameter name "
            f"and the fallback secret '{FALLBACK}' is not set"
        )
    if env == "prod" and not SSM_NAME.fullmatch(str(config.get("WafAclParameterName", ""))):
        raise cfn.DeployError("WafAclParameterName in parameters/prod.json is not an SSM parameter name")


def connection_arn(env: str, environ: Mapping[str, str] | None = None) -> str:
    """The connection ARN: the fallback secret, else the baseline SSM parameter. Format-checked, never printed."""
    source = os.environ if environ is None else environ
    value = source.get(FALLBACK, "").strip()
    if not value:
        name = str(cfn.load_parameters(env)["Parameters"]["BaselineConnectionParameterName"])
        done = cfn.run(
            ["aws", "ssm", "get-parameter", "--name", name, "--query", "Parameter.Value", "--output", "text"],
            check=False,
        )
        if done.returncode != 0:
            raise cfn.DeployError(f"cannot read the baseline connection parameter {name} (does the role allow it?)")
        value = done.stdout.strip()
    if not CONNECTION_ARN.fullmatch(value):
        raise cfn.DeployError("the connection ARN does not have the expected format")
    return value


def command_check(args: argparse.Namespace) -> int:
    check(args.env)
    print("Argo CD inputs are present and well formed")
    return 0


def command_resolve(args: argparse.Namespace) -> int:
    value = connection_arn(args.env)
    print(f"::add-mask::{value}")
    with Path(args.github_env).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"CFN_PARAM_CodeConnectionArn={value}\n")
    print("The connection ARN was read, checked and passed to the stack step (masked)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    check_parser = sub.add_parser("check")
    check_parser.add_argument("--env", required=True, choices=["dev", "prod"])
    check_parser.set_defaults(handler=command_check)
    resolve = sub.add_parser("resolve")
    resolve.add_argument("--env", required=True, choices=["dev", "prod"])
    resolve.add_argument("--github-env", required=True)
    resolve.set_defaults(handler=command_resolve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except cfn.DeployError as exc:
        print(f"::error::{cfn.redact_account_ids(str(exc))}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
