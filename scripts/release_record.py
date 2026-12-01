"""Record a release in the configuration repository (spec 002, I4.2).

    python scripts/release_record.py --env dev --mode controller|release --workdir <clone>

Inputs from the environment: IMAGE_DIGEST and CHART_REVISION (mode release), LBC_CHART_VERSION (mode controller),
GITHUB_REF_NAME and GITHUB_REF (the ref of the run; prod needs refs/heads/main),
GITHUB_RUN_ID (named in the commit message), GITOPS_TOKEN (optional; used only
through a Git credential helper that reads the variable when Git asks, so it is never in a command line, a URL, a log
or an error message). The folder `--workdir` is a clone of the configuration repository, which is per environment
(dev and prod each have their own); the ref check and the `eks/<env>/` guard below stay as a second line behind the
deployment branch policies of the GitHub environments.

The script writes only `eks/<env>/values.yaml`, makes one commit and pushes it (one rebase and retry on a
non-fast-forward; a push that fails leaves the clone as it was before the commit, so a rerun cannot report
success). Equal values: no commit, exit 0 and the word "unchanged". It prints the commit id of the
configuration repository as `config-commit <sha>` (and writes `config_commit=<sha>` to GITHUB_OUTPUT when set) for the
wait step. Every printed line passes the redaction filter.

Standard library plus the git command line.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from redaction import redact

ENVIRONMENTS = ("dev", "prod")
MODES = ("controller", "release")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,40}")
KEY_LINE = re.compile(r'^  (imageDigest|chartRevision|controllerVersion): "([^"\n]*)"$')
KEYS = ("imageDigest", "chartRevision", "controllerVersion")
HEADER = (
    "# Recorded by the deployment pipeline; do not edit by hand.\n"
    "# Every value is quoted: an unquoted commit made of digits would be read as a number.\n"
)
TOKEN_VARIABLE = "GITOPS_TOKEN"  # noqa: S105 - the name of the variable, not a value
GITHUB_HOST = "https://github.com"
PROD_REF = "refs/heads/main"
CREDENTIAL_HELPER = '!f() { echo "username=x-access-token"; echo "password=${GITOPS_TOKEN}"; }; f'
COMMIT_IDENTITY = ("-c", "user.name=calculator-deploy", "-c", "user.email=calculator-deploy@users.noreply.github.com")
NON_FAST_FORWARD = ("non-fast-forward", "fetch first")
GIT_TIMEOUT_SECONDS = 120


class RecordError(Exception):
    """A refusal or failure; the message never holds a secret."""


def scrub(text: str) -> str:
    token = os.environ.get(TOKEN_VARIABLE, "")
    if token:
        text = text.replace(token, "***")
    return redact(text)


def credential_options() -> list[str]:
    """Reset every inherited helper, then answer with the token for the GitHub host only."""
    return ["-c", "credential.helper=", "-c", f"credential.{GITHUB_HOST}.helper={CREDENTIAL_HELPER}"]


def git(workdir: Path, *args: str, check: bool = True, remote: bool = False) -> subprocess.CompletedProcess[str]:
    """Run git in the clone. Network commands get the credential helper; no token ever enters the arguments."""
    command = ["git", "-C", str(workdir)]
    if remote and os.environ.get(TOKEN_VARIABLE):
        command += credential_options()
    command += [*COMMIT_IDENTITY, *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(  # noqa: S603 - fixed git arguments
            command, capture_output=True, text=True, encoding="utf-8", env=env, timeout=GIT_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise RecordError(f"git {args[0]} timed out") from exc
    if check and result.returncode != 0:
        raise RecordError(f"git {args[0]} failed: {scrub(result.stderr.strip() or result.stdout.strip())}")
    return result


def read_inputs(mode: str) -> dict[str, str]:
    """The values this mode writes, validated before anything changes."""
    if mode == "release":
        digest = os.environ.get("IMAGE_DIGEST", "")
        revision = os.environ.get("CHART_REVISION", "")
        if not DIGEST.fullmatch(digest):
            raise RecordError("IMAGE_DIGEST must be sha256: followed by 64 lower-case hex digits")
        if not REVISION.fullmatch(revision):
            raise RecordError("CHART_REVISION must be a full commit id of 40 lower-case hex digits")
        return {"imageDigest": digest, "chartRevision": revision}
    version = os.environ.get("LBC_CHART_VERSION", "")
    if not VERSION.fullmatch(version):
        raise RecordError("LBC_CHART_VERSION must be one exact version such as 3.6.0 (no range, tag or prefix)")
    return {"controllerVersion": version}


def check_ref(env: str) -> None:
    if env != "prod":
        return
    on_main = os.environ.get("GITHUB_REF_NAME", "") == "main" and os.environ.get("GITHUB_REF", "") == PROD_REF
    if not on_main:
        raise RecordError("prod is recorded only from the main branch")


def check_run_id() -> str:
    run_id = os.environ.get("GITHUB_RUN_ID", "manual")
    if not RUN_ID.fullmatch(run_id):
        raise RecordError("GITHUB_RUN_ID has an unexpected format")
    return run_id


def check_workdir(workdir: Path, env: str) -> str:
    """The branch to push; refuses a staged change outside eks/<env>/."""
    if git(workdir, "rev-parse", "--git-dir", check=False).returncode != 0:
        raise RecordError(f"{workdir.name} is not a Git repository")
    for name in git(workdir, "diff", "--cached", "--name-only").stdout.splitlines():
        if not name.startswith(f"eks/{env}/"):
            raise RecordError(f"a staged change outside eks/{env}/ is not allowed: {name}")
    branch = git(workdir, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch == "HEAD":
        raise RecordError("the clone is on a detached HEAD")
    return branch


def render(values: dict[str, str]) -> str:
    lines = [HEADER, "release:\n"]
    lines += [f'  {key}: "{values[key]}"\n' for key in KEYS if key in values]
    return "".join(lines)


def read_values(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    found = (KEY_LINE.match(line) for line in path.read_text(encoding="utf-8").splitlines())
    return {match[1]: match[2] for match in found if match}


def write_values(workdir: Path, env: str, changes: dict[str, str]) -> Path:
    path = workdir / "eks" / env / "values.yaml"
    if path.parent.is_symlink() or path.is_symlink():
        raise RecordError(f"eks/{env} and its values.yaml must not be symbolic links")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render({**read_values(path), **changes}), encoding="utf-8", newline="\n")
    return path


def head_commit(workdir: Path) -> str:
    return git(workdir, "rev-parse", "HEAD").stdout.strip()


def push(workdir: Path, branch: str) -> None:
    refspec = f"HEAD:refs/heads/{branch}"
    result = git(workdir, "push", "origin", refspec, check=False, remote=True)
    if result.returncode == 0:
        return
    if not any(marker in result.stderr for marker in NON_FAST_FORWARD):
        raise RecordError(f"git push was rejected: {scrub(result.stderr.strip())}")
    git(workdir, "fetch", "origin", branch, remote=True)
    if git(workdir, "rebase", f"origin/{branch}", check=False).returncode != 0:
        git(workdir, "rebase", "--abort", check=False)
        raise RecordError("git push failed: the rebase onto the remote branch conflicts")
    retry = git(workdir, "push", "origin", refspec, check=False, remote=True)
    if retry.returncode != 0:
        raise RecordError(f"git push failed after one rebase: {scrub(retry.stderr.strip())}")


def announce(commit: str) -> None:
    print(f"config-commit {commit}")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"config_commit={commit}\n")


def record(env: str, mode: str, workdir: Path) -> None:
    changes = read_inputs(mode)
    check_ref(env)
    run_id = check_run_id()
    branch = check_workdir(workdir, env)
    relative = f"eks/{env}/values.yaml"
    write_values(workdir, env, changes)
    git(workdir, "add", "--", relative)
    if git(workdir, "diff", "--cached", "--quiet", "--", relative, check=False).returncode == 0:
        print(f"unchanged: {relative} already holds these values, no commit")
        announce(head_commit(workdir))
        return
    subject = (
        f"controller {changes['controllerVersion']}"
        if mode == "controller"
        else f"release {changes['chartRevision'][:7]}"
    )
    before = head_commit(workdir)
    git(workdir, "commit", "--only", "-m", f"Record {subject} for {env} (run {run_id})", "--", relative)
    try:
        push(workdir, branch)
    except RecordError:
        git(workdir, "reset", "--soft", before)
        git(workdir, "reset", "--quiet", "--", relative)
        raise
    print(f"recorded {mode} in {relative}")
    announce(head_commit(workdir))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0] if __doc__ else None)
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--workdir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        record(args.env, args.mode, args.workdir)
    except RecordError as exc:
        print(f"release_record: {scrub(str(exc))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
