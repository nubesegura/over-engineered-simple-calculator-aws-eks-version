"""Package the deployment source archive and run the CodeBuild deployment project with it.

Steps of `run`: build a deterministic zip of scripts/, chart-addons/, chart/ and gitops/ (all without their
tests), compute its SHA-256, upload it to the SAM artifact bucket under <repo-name>/<env>/ (the bucket
is read from the output of the aws-sam-cli-managed-default stack), start the project of the deploy stack
with sourceLocationOverride and the environment variables SOURCE_SHA256 and DEPLOY_COMMAND, wait for the
build, print the last log lines (account ids masked) and write the outcome to the job summary. A build that
does not succeed makes the command fail.

The project runs only these commands (spec 002, requirements 14.2 and 14.3). The calculator and the controller are
deployed by Argo CD, so `deploy` and `uninstall` are refused. Each command accepts only its own names, each with a
format check, and no value that holds an account id: the stack and parameter values are read by name inside the build.

    python scripts/run_deploy_build.py run --env dev --command addons
    WEB_ORIGIN=... python scripts/run_deploy_build.py run --env dev --command register --pass WEB_ORIGIN ...
    python scripts/run_deploy_build.py run --env dev --command status --app platform --revision <40 hex> --timeout 900
    python scripts/run_deploy_build.py run --env dev --command unregister --step root
    python scripts/run_deploy_build.py zip            # only build the archive and print its SHA-256

Standard library plus the AWS CLI (through cfn_deploy.run). Writes to AWS only when run by the pipeline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import cfn_deploy as cfn

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = REPO_ROOT / ".build" / "deploy-source"
SOURCE_DIRS = ("scripts", "chart-addons", "chart", "gitops")
IGNORED_PARTS = {"__pycache__", "tests", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
IGNORED_SUFFIXES = {".pyc", ".pyo"}
FIXED_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o644 << 16
COMMANDS = ("addons", "register", "status", "unregister")
ARGOCD_PATH_COMMANDS = ("deploy", "uninstall")
BUILD_TIMEOUT_SECONDS = 45 * 60
BUILD_POLL_SECONDS = 15
LOG_LINES = 60
# Build budget (TimeoutInMinutes 30 in templates/deploy.yaml): the install phase takes about 3 minutes and the
# calculator status waits up to 5 minutes for the load balancer address after the wait of --timeout.
STATUS_TIMEOUT_MAX_SECONDS = 1000
STATUS_APPS = ("platform", "calculator")
UNREGISTER_STEPS = ("root", "calculator", "autoscaler", "platform", "leftovers")
COMMIT = re.compile(r"[0-9a-f]{40}")
# An account id is twelve digits. No override may hold such a run (a commit is never passed as a value).
ACCOUNT_ID_RUN = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
SSM_NAME = re.compile(r"/[A-Za-z0-9_./-]{1,1000}")
TAG_VALUE = re.compile(r"[A-Za-z0-9 _.:/=+@-]{1,256}")
# Names that --pass may read from the environment of this process (never from a command line) with the commands
# that accept them. DEPLOY_COMMAND, SOURCE_SHA256 and SOURCE_COMMIT are set here and are not in the list. WEB_ORIGIN
# and the Cognito ids are plain values (as the pipeline always passed them); the connection and the web ACL are
# read by their SSM parameter name inside the build because their values carry the account id. Values are never printed.
REGISTER_REQUIRED = (
    "GITHUB_ORGANIZATION",
    "CONFIG_REPOSITORY_NAME",
    "CONNECTION_PARAMETER",
    "WEB_ORIGIN",
    "COGNITO_USER_POOL_ID",
    "COGNITO_APP_CLIENT_ID",
)
REGISTER_OPTIONAL = ("WAF_ACL_PARAMETER", "AWS_REGION")
TAG_NAMES = ("TAG_TEAM_OWNER", "TAG_PROJECT_NAME", "TAG_APP_NAME", "TAG_REPO_NAME")
PASSTHROUGH_BY_COMMAND: dict[str, tuple[str, ...]] = {
    "addons": (),
    "register": (*REGISTER_REQUIRED, *REGISTER_OPTIONAL, *TAG_NAMES),
    "status": ("AWS_REGION", *TAG_NAMES),
    "unregister": ("AWS_REGION",),
}
PASSTHROUGH_ALLOWED = tuple(dict.fromkeys(n for names in PASSTHROUGH_BY_COMMAND.values() for n in names))
PASSTHROUGH_FORMATS = {
    "GITHUB_ORGANIZATION": re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}"),
    "CONFIG_REPOSITORY_NAME": re.compile(r"[A-Za-z0-9._-]{1,100}"),
    "CONNECTION_PARAMETER": SSM_NAME,
    "WAF_ACL_PARAMETER": SSM_NAME,
    "WEB_ORIGIN": re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]+)?"),
    "COGNITO_USER_POOL_ID": re.compile(r"[a-z0-9-]+_[A-Za-z0-9]+"),
    "COGNITO_APP_CLIENT_ID": re.compile(r"[a-z0-9]{1,128}"),
    "AWS_REGION": re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]"),
    **{name: TAG_VALUE for name in TAG_NAMES},
}


def source_files(root: Path = REPO_ROOT) -> list[Path]:
    """Files of the archive, sorted by their archive path."""
    found: list[Path] = []
    for name in SOURCE_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            relative = path.relative_to(root)
            if not path.is_file() or IGNORED_PARTS & set(relative.parts) or path.suffix in IGNORED_SUFFIXES:
                continue
            found.append(path)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def build_archive(root: Path = REPO_ROOT, target: Path | None = None) -> tuple[Path, str]:
    """Write the deterministic zip (sorted entries, fixed timestamps and modes) and return it with its SHA-256."""
    target = target or OUTPUT_DIR / "source.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    files = source_files(root)
    if not any(p.relative_to(root).as_posix() == "scripts/helm_addons.sh" for p in files):
        raise cfn.DeployError("scripts/helm_addons.sh is missing: nothing to run in the build")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            info = zipfile.ZipInfo(path.relative_to(root).as_posix(), FIXED_TIMESTAMP)
            info.external_attr = FILE_MODE | (0o111 << 16 if path.suffix == ".sh" else 0)
            info.compress_type = zipfile.ZIP_DEFLATED
            data = path.read_bytes()
            archive.writestr(info, data.replace(b"\r\n", b"\n") if path.suffix in {".sh", ".yml", ".yaml"} else data)
    return target, hashlib.sha256(target.read_bytes()).hexdigest()


def artifact_bucket() -> str:
    """Name of the SAM managed artifact bucket (output of the SAM managed stack)."""
    return cfn.sam_artifact_bucket()


def tail_log(build: dict[str, Any]) -> list[str]:
    logs = build.get("logs") or {}
    group, stream = logs.get("groupName"), logs.get("streamName")
    if not group or not stream:
        return ["(the build has no log stream)"]
    page = cfn.aws_json(
        [
            "logs",
            "get-log-events",
            "--log-group-name",
            group,
            "--log-stream-name",
            stream,
            "--limit",
            str(LOG_LINES),
            "--no-start-from-head",
        ],
        check=False,
    )
    messages = [e.get("message", "").rstrip() for e in (page or {}).get("events", [])]
    return [cfn.redact_account_ids(m) for m in messages] or ["(no log lines yet)"]


def wait_build(build_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + BUILD_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        data = cfn.aws_json(["codebuild", "batch-get-builds", "--ids", build_id])
        build: dict[str, Any] = data["builds"][0]
        if build.get("buildStatus") != "IN_PROGRESS":
            return build
        time.sleep(BUILD_POLL_SECONDS)
    raise cfn.DeployError("timed out waiting for the deployment build")


def validate_command(command: str) -> str:
    """The command when the project may run it; the old release path and anything else are refused by name."""
    if command in ARGOCD_PATH_COMMANDS:
        raise cfn.DeployError(
            f"the command {command} no longer exists: Argo CD deploys and removes the calculator and the controller "
            "(commit to the configuration repository, then use register, status or unregister)"
        )
    if command not in COMMANDS:
        raise cfn.DeployError(f"the command {command} is not allowed: use one of {', '.join(COMMANDS)}")
    return command


def checked(name: str, value: str, pattern: re.Pattern[str]) -> str:
    """The value when it matches its format and holds no account id. Never echoes it."""
    if not pattern.fullmatch(value):
        raise cfn.DeployError(f"{name} does not have the expected format")
    if ACCOUNT_ID_RUN.search(value):
        raise cfn.DeployError(
            f"{name} holds a twelve-digit id: pass the name of a parameter, not a value with an account"
        )
    return value


def option_values(command: str, options: Mapping[str, str | None]) -> dict[str, str]:
    """Overrides defined by --app, --revision, --timeout and --step (commands status and unregister), each checked."""
    owned = {"status": ("app", "revision", "timeout"), "unregister": ("step",)}.get(command, ())
    given = {name: value for name, value in options.items() if value}
    stray = [f"--{name}" for name in given if name not in owned]
    if stray:
        raise cfn.DeployError(f"{', '.join(stray)} not accepted by the command {command}")
    if command == "status":
        if given.get("app") not in STATUS_APPS:
            raise cfn.DeployError(f"--app must be one of {', '.join(STATUS_APPS)}")
        if not COMMIT.fullmatch(given.get("revision", "")):
            raise cfn.DeployError("--revision must be a full commit id of 40 lower-case hex digits")
        timeout = given.get("timeout", "")
        if not re.fullmatch(r"[0-9]{1,4}", timeout) or not 1 <= int(timeout) <= STATUS_TIMEOUT_MAX_SECONDS:
            raise cfn.DeployError(
                f"--timeout must be 1 to {STATUS_TIMEOUT_MAX_SECONDS} seconds (the build lasts 30 minutes)"
            )
        return {"ARGOCD_APP": given["app"], "ARGOCD_REVISION": given["revision"], "ARGOCD_TIMEOUT": timeout}
    if command == "unregister":
        if given.get("step") not in UNREGISTER_STEPS:
            raise cfn.DeployError(f"--step must be one of {', '.join(UNREGISTER_STEPS)}")
        return {"UNREGISTER_STEP": given["step"]}
    return {}


def build_overrides(
    command: str, names: list[str], env: str = "dev", environ: Mapping[str, str] | None = None
) -> list[dict[str, str]]:
    """StartBuild overrides for the names that the command accepts. Fails without printing any value.

    A required name (command register) must be passed and non-empty; an optional name that is empty is left out.
    The web ACL parameter is required in prod (the chart refuses a prod render without it as well).
    """
    source = os.environ if environ is None else environ
    allowed = PASSTHROUGH_BY_COMMAND[validate_command(command)]
    unknown = [n for n in names if n not in allowed]
    if unknown:
        raise cfn.DeployError(f"not allowed as an override of the command {command}: {', '.join(unknown)}")
    required = (*REGISTER_REQUIRED, *(("WAF_ACL_PARAMETER",) if env == "prod" else ())) if command == "register" else ()
    absent = [n for n in required if n not in names]
    if absent:
        raise cfn.DeployError(f"the command {command} needs {', '.join(absent)}")
    overrides: list[dict[str, str]] = []
    for name in dict.fromkeys(names):
        value = source.get(name, "").strip()
        if not value:
            if name in required:
                raise cfn.DeployError(f"{name} is empty: set it before starting the build")
            continue
        overrides.append({"name": name, "value": checked(name, value, PASSTHROUGH_FORMATS[name]), "type": "PLAINTEXT"})
    return overrides


def archived_commit(root: Path = REPO_ROOT) -> str:
    """The commit that the source archive was built from: HEAD, with the archived folders unchanged.

    `git status` does not list ignored files, which the archive would include. On a clean CI checkout there are none
    (the archived folders hold only tracked files); on a developer machine the archive is a local build, not a release.
    """
    changed = cfn.run(["git", "-C", str(root), "status", "--porcelain", "--", *SOURCE_DIRS], check=False)
    if changed.returncode != 0 or changed.stdout.strip():
        raise cfn.DeployError(
            "the archived folders differ from the checked out commit: register needs a clean checkout"
        )
    head = cfn.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=False)
    commit = head.stdout.strip()
    if head.returncode != 0 or not COMMIT.fullmatch(commit):
        raise cfn.DeployError("cannot read the commit of the checkout")
    return commit


def command_run(args: argparse.Namespace) -> int:
    command = validate_command(args.command)
    config = cfn.load_parameters(args.env)
    repo_name = config["Tags"]["repo-name"]
    # all checks before anything is uploaded
    extra = build_overrides(command, args.passthrough or [], args.env)
    extra += [
        {"name": n, "value": v, "type": "PLAINTEXT"}
        for n, v in option_values(
            command, {"app": args.app, "revision": args.revision, "timeout": args.timeout, "step": args.step}
        ).items()
    ]
    if command == "register":
        extra.append({"name": "SOURCE_COMMIT", "value": archived_commit(), "type": "PLAINTEXT"})
    archive, sha256 = build_archive()
    key = f"{repo_name}/{args.env}/source-{sha256}.zip"
    bucket = artifact_bucket()
    cfn.run(["aws", "s3", "cp", "--only-show-errors", str(archive), f"s3://{bucket}/{key}"])
    project = cfn.stack_outputs(cfn.find_entry(args.env, "deploy")["stack"])["ProjectName"]
    overrides = [
        {"name": "SOURCE_SHA256", "value": sha256, "type": "PLAINTEXT"},
        {"name": "DEPLOY_COMMAND", "value": args.command, "type": "PLAINTEXT"},
        *extra,
    ]
    started = cfn.aws_json(
        [
            "codebuild",
            "start-build",
            "--project-name",
            project,
            "--source-type-override",
            "S3",
            "--source-location-override",
            f"{bucket}/{key}",
            "--environment-variables-override",
            json.dumps(overrides),
        ]
    )
    build_id = started["build"]["id"]
    print(f"Build started: {build_id} (command {args.command}, source sha256 {sha256})")
    build = wait_build(build_id)
    status = str(build.get("buildStatus"))
    lines = tail_log(build)
    print("::group::Last build log lines")
    print("\n".join(lines))
    print("::endgroup::")
    summary = [
        f"### Deployment build ({args.command}) in {args.env}",
        "",
        f"- Project: `{project}`",
        f"- Build id: `{build_id}`",
        f"- Source archive SHA-256: `{sha256}`",
        f"- Result: **{status}**",
        "",
        "Last log lines:",
        "```",
        *lines,
        "```",
    ]
    cfn.write_step_summary(summary)
    if status != "SUCCEEDED":
        print(f"::error::Deployment build ended with {status}")
        return 1
    return 0


def command_zip(_args: argparse.Namespace) -> int:
    archive, sha256 = build_archive()
    print(f"{sha256}  {archive}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run")
    run.add_argument("--env", required=True, choices=["dev", "prod"])
    run.add_argument("--command", required=True, help=f"one of {', '.join(COMMANDS)}")
    run.add_argument("--app", help="status: platform or calculator")
    run.add_argument("--revision", help="status: the commit of the configuration repository to wait for (40 hex)")
    run.add_argument("--timeout", help="status: seconds to wait")
    run.add_argument("--step", help="unregister: root, calculator, autoscaler, platform or leftovers")
    run.add_argument(
        "--pass",
        dest="passthrough",
        action="append",
        choices=PASSTHROUGH_ALLOWED,
        metavar="NAME",
        help="environment variable to pass to the build (value read from this process; allow-list only)",
    )
    run.set_defaults(handler=command_run)
    sub.add_parser("zip").set_defaults(handler=command_zip)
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
