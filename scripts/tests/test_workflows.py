"""Static checks of the deployment workflows (task 4.8 subset): triggers, prod refusal, pinned actions, secrets."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
import yaml
from conftest import REPO

WORKFLOWS = REPO / ".github" / "workflows"
SHA_PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
SECRET_REFERENCE = re.compile(r"\$\{\{\s*secrets\.[A-Za-z0-9_]+\s*\}\}")


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    """PyYAML reads the key `on` as True."""
    raw: dict[Any, Any] = workflow
    value = raw.get("on", raw.get(True))
    if isinstance(value, dict):
        return value
    return {key: None for key in ([value] if isinstance(value, str) else list(value or []))}


def steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


ALL = sorted(path.name for path in WORKFLOWS.glob("*.yml"))
DEPLOY_SECRETS = {
    "ROLE_ARN",
    "AWS_ACCOUNT_ID",
    "SUPPORT_EMAIL",
    "ARGOCD_IDC_INSTANCE_ARN",
    "ARGOCD_CONNECTION_ARN",
    "ARGOCD_ADMIN_IDENTITY_ID",
    "GITOPS_APP_PRIVATE_KEY",
}


@pytest.mark.parametrize("name", ALL)
def test_workflows_parse(name: str) -> None:
    assert isinstance(load(name)["jobs"], dict)


def test_deploy_dev_is_manual_only_and_serialised() -> None:
    workflow = load("deploy-dev.yml")
    assert workflow["name"] == "Deploy DEV"
    assert set(triggers(workflow)) == {"workflow_dispatch"}  # no push trigger until task 4.8 is completed
    assert workflow["concurrency"]["group"] == "deploy-dev"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert workflow["jobs"]["ci"]["uses"] == "./.github/workflows/ci.yml"
    deploy = workflow["jobs"]["deploy"]
    assert deploy["needs"] == "ci"
    assert deploy["uses"] == "./.github/workflows/deploy.yml"
    assert deploy["with"] == {"environment": "dev", "ignore_nat_window": "${{ inputs.ignore_nat_window }}"}
    # secrets are passed one by one (never `inherit`), so a new secret is never exposed by accident
    assert set(deploy["secrets"]) == DEPLOY_SECRETS


def test_there_is_no_prod_destroy_workflow() -> None:
    assert not list(WORKFLOWS.glob("destroy-prod*"))  # destroying prod stays manual, with typed confirmation


def test_deploy_is_reusable_with_least_privilege() -> None:
    workflow = load("deploy.yml")
    call = triggers(workflow)["workflow_call"]
    assert call["inputs"]["environment"]["required"] is True
    assert workflow["permissions"] == {"id-token": "write", "contents": "read"}


def test_deploy_refuses_other_environments_and_prod_outside_main_before_anything_else() -> None:
    first = steps(load("deploy.yml"))[0]
    assert first["env"] == {"TARGET": "${{ inputs.environment }}", "REF": "${{ github.ref }}"}
    assert '"$REF" != "refs/heads/main"' in first["run"] and "exit 1" in first["run"]
    assert "dev) ;;" in first["run"] and "use dev or prod" in first["run"]


def test_deploy_runs_the_guards_in_order_and_builds_after_the_stacks() -> None:
    workflow = load("deploy.yml")
    runs = [step["run"] for step in steps(workflow) if "run" in step]
    joined = "\n".join(runs)
    order = [
        "aws sts get-caller-identity",
        'iac_owner_guard.py check --tool cloudformation --env "$ENVIRONMENT"',
        "package_rotation.py",
        'cfn_deploy.py deploy --env "$ENVIRONMENT" --through "$THROUGH_UNIT"\n',
        'run_deploy_build.py run --env "$ENVIRONMENT" --command addons',
        'run_deploy_build.py run --env "$ENVIRONMENT" --command register',
        "discover_targets.py --cluster-name",
        'cfn_deploy.py deploy --env "$ENVIRONMENT" --only',
    ]
    positions = [joined.index(item) for item in order]
    assert positions == sorted(positions)
    assert workflow["env"]["LAST_UNIT"] == "alarms"


def test_account_comparison_is_masked() -> None:
    step = next(s for s in steps(load("deploy.yml")) if s.get("name") == "Verify target AWS account")
    assert "::add-mask::$ACTUAL_ACCOUNT" in step["run"]
    assert step["env"]["EXPECTED_ACCOUNT"] == "${{ secrets.AWS_ACCOUNT_ID }}"
    assert "echo" not in step["run"].replace('echo "::add-mask', "").replace('echo "::error::The credentials', "")


@pytest.mark.parametrize("name", ALL)
def test_actions_are_pinned_by_commit_sha(name: str) -> None:
    for step in steps(load(name)):
        if "uses" in step:
            assert SHA_PINNED.match(step["uses"]), f"{name}: {step['uses']} is not pinned by a 40-hex SHA"


@pytest.mark.parametrize("name", ALL)
def test_secrets_never_appear_in_run_scripts(name: str) -> None:
    """Secrets reach scripts only through env; they are never interpolated into the shell text."""
    for step in steps(load(name)):
        assert not SECRET_REFERENCE.search(step.get("run", "")), f"{name}: secret in run of {step.get('name')}"


def test_secrets_are_not_printed() -> None:
    secret_variables = {"EXPECTED_ACCOUNT", "CFN_PARAM_SupportEmail", "ROLE_ARN", "SUPPORT_EMAIL"}
    for name in ("deploy.yml", "deploy-dev.yml", "deploy-prod.yml"):
        for step in steps(load(name)):
            for line in step.get("run", "").splitlines():
                if re.match(r"\s*(echo|printf|cat)\b", line):
                    assert not any(
                        f"${variable}" in line or f"${{{variable}}}" in line for variable in secret_variables
                    )
                assert "set -x" not in line


def test_support_email_reaches_the_script_through_the_environment() -> None:
    step = next(s for s in steps(load("deploy.yml")) if "cfn_deploy.py deploy" in s.get("run", ""))
    assert step["env"]["CFN_PARAM_SupportEmail"] == "${{ secrets.SUPPORT_EMAIL }}"


def test_deploy_uses_the_tool_versions_of_ci() -> None:
    ci_env = load("ci.yml")["env"]
    deploy_env = load("deploy.yml")["env"]
    for key in ("PYTHON_VERSION", "CFN_LINT_VERSION", "SAM_CLI_VERSION"):
        assert deploy_env[key] == ci_env[key]


def test_last_unit_exists_in_the_dev_stack_list() -> None:
    import json

    units = [
        e["unit"] for e in json.loads((REPO / "templates" / "stacks.json").read_text("utf-8"))["environments"]["dev"]
    ]
    assert load("deploy.yml")["env"]["LAST_UNIT"] in units


def test_ci_installs_pinned_helm_with_checksum_and_shellcheck() -> None:
    env = load("ci.yml")["env"]
    assert env["HELM_VERSION"] == "v3.22.0"
    assert re.fullmatch("[0-9a-f]{64}", env["HELM_AMD64_SHA256"])
    text = " ".join(step.get("run", "") for step in steps(load("ci.yml")))
    assert "sha256sum -c" in text and "shellcheck scripts/*.sh" in text
    # the arm64 pin of the build project belongs to the same release
    assert env["HELM_VERSION"] in (REPO / "templates" / "deploy.yaml").read_text(encoding="utf-8")


def test_nat_window_preflight_runs_after_the_account_check_and_has_an_override() -> None:
    deploy = load("deploy.yml")
    names = [step.get("name") for step in steps(deploy)]
    # it reads the keep-up SSM parameter, so it needs the verified credentials; no stack is touched before it
    assert names.index("Verify target AWS account") < names.index("NAT window preflight")
    assert names.index("NAT window preflight") < names.index("Owner guard (CloudFormation only)")
    override = triggers(deploy)["workflow_call"]["inputs"]["ignore_nat_window"]
    assert override["type"] == "boolean" and override["default"] is False
    dispatch = triggers(load("deploy-dev.yml"))["workflow_dispatch"]["inputs"]["ignore_nat_window"]
    assert dispatch["type"] == "boolean" and dispatch["default"] is False


def test_ci_has_the_application_jobs_with_postgres_and_the_skip_guard() -> None:
    ci = load("ci.yml")
    assert {"iac", "python-core", "chart", "image"} <= set(ci["jobs"])
    assert ci["permissions"] == {"contents": "read"}
    core = ci["jobs"]["python-core"]
    postgres = core["services"]["postgres"]
    assert re.fullmatch(r"postgres:17\.\d+@sha256:[0-9a-f]{64}", postgres["image"])
    assert "--health-cmd" in postgres["options"]
    assert core["env"]["TEST_DATABASE_URL"].startswith("postgresql://postgres:")  # superuser of the service
    assert postgres["env"]["POSTGRES_USER"] == "postgres"
    runs = "\n".join(step.get("run", "") for step in core["steps"])
    for command in ("ruff check", "ruff format --check", "mypy", "lint-imports", "pytest -q", "pip check", "pip-audit"):
        assert command in runs
    guard = next(step for step in core["steps"] if "skipped" in step.get("name", "").lower())
    assert "-m postgres" in guard["run"] and "--no-cov" in guard["run"] and "exit 1" in guard["run"]


def test_ci_chart_and_image_jobs() -> None:
    ci = load("ci.yml")
    chart_runs = "\n".join(step.get("run", "") for step in ci["jobs"]["chart"]["steps"])
    assert "helm lint chart" in chart_runs and "sha256sum -c" in chart_runs and "pytest chart/tests" in chart_runs
    image = ci["jobs"]["image"]
    assert image["needs"] == "python-core"
    image_runs = "\n".join(step.get("run", "") for step in image["steps"])
    assert "docker buildx build --load --platform linux/arm64 --build-context rotation=src/rotation" in image_runs
    assert "-f src/backend/Dockerfile" in image_runs
    assert image["runs-on"] == "ubuntu-latest" and "arm" not in image["runs-on"]
    uses = {step["uses"].split("@")[0]: step["uses"] for step in image["steps"] if "uses" in step}
    assert uses["docker/setup-qemu-action"].startswith(
        "docker/setup-qemu-action@99012661954931238ded8c8b007157a8430204e1"
    )
    assert uses["docker/setup-buildx-action"].startswith(
        "docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069"
    )
    assert image_runs.count("--platform linux/arm64") >= 5
    assert "uid=10001*gid=10001*" in image_runs and "Usage: calculator" in image_runs and "/health" in image_runs
    assert "--read-only" in image_runs and "docker rm --force" in image_runs
    assert "ingest" in image_runs and "-eq 2" in image_runs
    assert "docker push" not in image_runs and "login" not in image_runs
    assert "Dockerfile" in next(s for s in image["steps"] if s.get("id") == "dockerfile")["run"]


def step_index(workflow: dict[str, Any], name: str) -> int:
    return [step.get("name") for step in steps(workflow)].index(name)


def test_deploy_builds_pushes_and_deploys_in_order() -> None:
    workflow = load("deploy.yml")
    order = [
        "Configure AWS Credentials",
        "Verify target AWS account",
        "NAT window preflight",
        "Owner guard (CloudFormation only)",
        "Deploy the stacks (security through argocd)",
        "Install the cluster add-ons (CodeBuild, command addons)",
        "Set up QEMU (arm64)",
        "Set up Docker Buildx",
        "Log in to the image registry (ECR)",
        "Build and push the image (immutable tag, digest)",
        "Check that the archived commit exists in the repository",
        "Register the environment with Argo CD (CodeBuild, command register)",
        "Keep the recording scripts for the recording jobs",
        "Discover the alarm dimensions and build the reminder",
        "Deploy the alarms stack",
        "Deployment summary",
    ]
    positions = [step_index(workflow, name) for name in order]
    assert positions == sorted(positions)
    assert workflow["env"]["LAST_UNIT"] == "alarms" and workflow["env"]["THROUGH_UNIT"] == "argocd"
    assert set(triggers(load("deploy-dev.yml"))) == {"workflow_dispatch"}


def test_image_push_uses_buildx_arm64_ecr_login_and_an_immutable_tag() -> None:
    workflow = load("deploy.yml")
    by_name = {step.get("name"): step for step in steps(workflow)}
    login = by_name["Log in to the image registry (ECR)"]["run"]
    assert "aws ecr get-login-password | docker login --username AWS --password-stdin" in login
    assert "::add-mask::" in login and "${GITHUB_SHA::7}-${GITHUB_RUN_ID}" in login
    push = by_name["Build and push the image (immutable tag, digest)"]["run"]
    assert "docker buildx build --platform linux/arm64 --build-context rotation=src/rotation" in push
    assert "-f src/backend/Dockerfile" in push and "--push" in push and "--metadata-file" in push
    assert "containerimage.digest" in push and "describe-images" in push
    assert ":latest" not in push
    uses = {s["uses"].split("@")[0]: s["uses"] for s in steps(workflow) if "uses" in s}
    assert "99012661954931238ded8c8b007157a8430204e1" in uses["docker/setup-qemu-action"]
    assert "f87e5991a6d7451dcb8d9637bfbc97413f497069" in uses["docker/setup-buildx-action"]


def test_registration_passes_names_and_plain_values_only() -> None:
    workflow = load("deploy.yml")
    step = next(
        s
        for s in steps(workflow)
        if s.get("name") == "Register the environment with Argo CD (CodeBuild, command register)"
    )
    run = step["run"]
    assert "--command register" in run
    for name in (
        "GITHUB_ORGANIZATION",
        "CONFIG_REPOSITORY_NAME",
        "CONNECTION_PARAMETER",
        "WAF_ACL_PARAMETER",
        "WEB_ORIGIN",
        "COGNITO_USER_POOL_ID",
        "COGNITO_APP_CLIENT_ID",
        "AWS_REGION",
    ):
        assert f"--pass {name}" in run
    assert step["env"]["COGNITO_USER_POOL_ID"] == "${{ vars.COGNITO_USER_POOL_ID }}"
    # no stack output, queue URL, digest or ARN travels in an override: the build reads them by name
    for forbidden in ("--unit storage", "IMAGE_DIGEST", "ARN", "QUEUE", "add-mask"):
        assert forbidden not in run
    assert "--command deploy" not in "\n".join(s.get("run", "") for s in steps(workflow))


def test_argocd_inputs_are_checked_before_aws_and_resolved_after_the_account_check() -> None:
    workflow = load("deploy.yml")
    names = [s.get("name") for s in steps(workflow)]
    check = {s.get("name"): s for s in steps(workflow)}["Check the Argo CD inputs"]
    assert check["run"] == 'python scripts/argocd_inputs.py check --env "$ENVIRONMENT"'
    for variable in ("ARGOCD_IDC_INSTANCE_ARN", "ARGOCD_IDC_REGION", "ARGOCD_ADMIN_IDENTITY_ID", "GITOPS_APP_ID"):
        assert variable in check["env"]
    assert check["env"]["GITOPS_APP_PRIVATE_KEY_SET"] == "${{ secrets.GITOPS_APP_PRIVATE_KEY != '' }}"  # never the key
    assert names.index("Check the Argo CD inputs") < names.index("Configure AWS Credentials")
    assert names.index("Verify target AWS account") < names.index("Resolve the Argo CD connection")
    assert names.index("Resolve the Argo CD connection") < names.index("Deploy the stacks (security through argocd)")
    stacks = {s.get("name"): s for s in steps(workflow)}["Deploy the stacks (security through argocd)"]
    assert stacks["env"]["CFN_PARAM_ArgoCdAdminIdentityId"] == "${{ secrets.ARGOCD_ADMIN_IDENTITY_ID }}"


def test_configuration_check_fails_early_on_empty_cognito_variables_and_web_origin() -> None:
    step = next(s for s in steps(load("deploy.yml")) if s.get("name") == "Validate environment configuration")
    assert "COGNITO_USER_POOL_ID" in step["env"] and "COGNITO_APP_CLIENT_ID" in step["env"]
    assert ".Parameters.WebOrigin" in step["run"] and "parameters/${ENVIRONMENT}.json" in step["run"]
    assert "WebOrigin is empty" in step["run"]


def test_ci_never_pushes_images() -> None:
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "docker push" not in text and "--push" not in text and "docker login" not in text


def test_every_unit_up_to_the_last_one_has_its_template() -> None:
    last = load("deploy.yml")["env"]["LAST_UNIT"]
    stacks = json.loads((REPO / "templates" / "stacks.json").read_text(encoding="utf-8"))["environments"]["dev"]
    units = [entry["unit"] for entry in stacks]
    for entry in stacks[: units.index(last) + 1]:
        assert (REPO / entry["template"]).is_file(), entry["template"]


def test_alarms_are_deployed_alone_after_the_release_with_the_discovered_dimensions() -> None:
    by_name = {step.get("name"): step for step in steps(load("deploy.yml"))}
    discover = by_name["Discover the alarm dimensions and build the reminder"]["run"]
    assert 'discover_targets.py --cluster-name "$cluster" --enable-asg-metrics --github-env "$GITHUB_ENV"' in discover
    assert 'reminder_message.py --env "$ENVIRONMENT" --cluster-name "$cluster" --github-env "$GITHUB_ENV"' in discover
    assert "--unit cluster --key ClusterName" in discover
    # the first deployment stops before the alarms (their dimensions do not exist yet); the second one is --only
    assert '--through "$THROUGH_UNIT"' in by_name["Deploy the stacks (security through argocd)"]["run"]
    alarms_run = by_name["Deploy the alarms stack"]["run"].strip()
    assert alarms_run == 'python scripts/cfn_deploy.py deploy --env "$ENVIRONMENT" --only "$LAST_UNIT"'


def test_destroy_runs_the_uninstall_flow_inside_the_single_destroy_step() -> None:
    workflow = load("destroy-dev.yml")
    by_name = {step.get("name"): step for step in steps(workflow)}
    assert "Remove the API backend registration (SSM)" not in by_name  # now part of cfn_deploy.py destroy
    step = by_name["Destroy (CloudFormation)"]
    assert step["run"] == "python3 scripts/cfn_deploy.py destroy --env dev --mode destroy"
    assert "inputs.mode == 'destroy'" in step["if"]
    plan = by_name["Plan the destruction (CloudFormation)"]
    assert plan["run"].endswith("--mode plan") and "if" in plan
    names = [s.get("name") for s in steps(workflow)]
    assert names.index("Plan the destruction (CloudFormation)") < names.index("Destroy (CloudFormation)")
    assert "PLACEHOLDER" not in (WORKFLOWS / "destroy-dev.yml").read_text(encoding="utf-8")


def test_the_leftover_check_gets_the_identity_center_region_and_the_connection_name_but_no_value_of_either() -> None:
    step = {s.get("name"): s for s in steps(load("destroy-dev.yml"))}["Verify nothing is left behind"]
    assert step["env"]["ARGOCD_IDC_REGION"] == "${{ vars.ARGOCD_IDC_REGION }}"
    assert "--idc-region" in step["run"] and "--connection-parameter" in step["run"]
    assert "${{ secrets." not in step["run"] and "${{" not in step["run"]


def test_destroy_never_references_the_configuration_repository_and_reads_the_connection_only_in_the_check() -> None:
    workflow = load("destroy-dev.yml")
    for step in steps(workflow):
        code = "\n".join(str(step.get(key, "")) for key in ("run", "env", "with"))
        assert not re.search(r"GITOPS|codeconnections|CONFIG_REPO|CONFIG_REPOSITORY", code, re.I), step.get("name")
        if step.get("name") not in ("Verify nothing is left behind", "Validate environment configuration"):
            assert "connection" not in code.lower(), step.get("name")


def test_destroy_ends_with_the_deregistration_notice_only_in_destroy_mode() -> None:
    workflow = load("destroy-dev.yml")
    names = [s.get("name") for s in steps(workflow)]
    step = {s.get("name"): s for s in steps(workflow)}["Closing notice for the owner"]
    assert "inputs.mode == 'destroy'" in step["if"]
    assert "API_WEIGHT_EKS" in step["run"] and "shared-resources" in step["run"]
    assert "GITHUB_STEP_SUMMARY" in step["run"]
    assert names.index("Destroy (CloudFormation)") < names.index("Closing notice for the owner")


# --------------------------------------------------------------------------- production path (QG-001)
INTERPOLATION = re.compile(r"\$\{\{")


def test_deploy_prod_runs_only_on_push_to_main_or_manually_and_is_serialised() -> None:
    workflow = load("deploy-prod.yml")
    on = triggers(workflow)
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"] == {"branches": ["main"]}  # a pull request, develop or a tag never deploys prod
    assert workflow["concurrency"] == {"group": "deploy-prod", "cancel-in-progress": False}
    assert workflow["permissions"] == {"id-token": "write", "contents": "read"}


def test_deploy_prod_gate_order_ci_then_dry_run_then_apply() -> None:
    jobs = load("deploy-prod.yml")["jobs"]
    assert set(jobs) == {"ci", "plan", "apply"}
    assert jobs["plan"]["needs"] == "ci" and jobs["apply"]["needs"] == "plan"
    for name in ("plan", "apply"):
        assert jobs[name]["uses"] == "./.github/workflows/deploy.yml"
        assert jobs[name]["with"]["environment"] == "prod"
    assert set(jobs["apply"]["secrets"]) == DEPLOY_SECRETS  # never `inherit`
    # the dry run never records: only the apply call hands over the write-capable App key
    assert set(jobs["plan"]["secrets"]) == DEPLOY_SECRETS - {"GITOPS_APP_PRIVATE_KEY"}
    assert jobs["plan"]["with"]["dry_run"] is True and jobs["apply"]["with"]["dry_run"] is False
    assert "ignore_nat_window" not in jobs["apply"]["with"]  # the NAT window does not apply to prod


def test_every_prod_job_checks_that_the_ref_is_main() -> None:
    for name, job in load("deploy-prod.yml")["jobs"].items():
        assert job["if"] == "${{ github.ref == 'refs/heads/main' }}", name


def test_dry_run_steps_run_before_and_apply_steps_are_skipped_in_a_dry_run() -> None:
    workflow = load("deploy.yml")
    call = triggers(workflow)["workflow_call"]["inputs"]["dry_run"]
    assert call["type"] == "boolean" and call["default"] is False  # the default never plans only by accident
    by_name = {step.get("name"): step for step in steps(workflow)}
    dry = by_name["Dry run of the stacks, change sets without executing (plan only)"]
    assert dry["if"] == "${{ inputs.dry_run }}"
    assert dry["run"].endswith('deploy --env "$ENVIRONMENT" --through "$THROUGH_UNIT" --dry-run')
    version = by_name["Check the Kubernetes version (plan only)"]
    assert version["run"] == 'python scripts/eks_latest_version.py --env "$ENVIRONMENT"'
    names = [step.get("name") for step in steps(workflow)]
    assert names.index("Owner guard (CloudFormation only)") < names.index(dry["name"])
    assert names.index("Verify target AWS account") < names.index(dry["name"])
    assert names.index("Validate environment configuration") < names.index("Configure AWS Credentials")
    # everything after the dry run steps changes something and is skipped in a dry run; so are the jobs after the first
    deploy_names = [step.get("name") for step in workflow["jobs"]["deploy"]["steps"]]
    for name in deploy_names[deploy_names.index("Deploy the stacks (security through argocd)") :]:
        assert "!inputs.dry_run" in by_name[name]["if"], name
    for job in ("gitops", "finish"):
        assert "!inputs.dry_run" in workflow["jobs"][job]["if"], job
    # no other step may execute a change set or deploy
    for step in steps(workflow):
        if "--dry-run" in step.get("run", ""):
            continue
        if re.search(r"cfn_deploy.py deploy|run_deploy_build.py run|--push", step.get("run", "")):
            assert "!inputs.dry_run" in step.get("if", "") or "!inputs.dry_run" in job_of(workflow, step)["if"], step[
                "name"
            ]


def test_validation_fails_closed_for_prod_before_aws_is_touched() -> None:
    workflow = load("deploy.yml")
    step = next(s for s in steps(workflow) if s.get("name") == "Validate environment configuration")
    assert (
        "WAF_ACL_ARN_VAR" not in step["env"]
    )  # the web ACL is read by its parameter name (argocd_inputs.py checks it)
    for secret in ("ROLE_ARN", "AWS_ACCOUNT_ID", "SUPPORT_EMAIL"):
        assert step["env"][f"{secret}_SET"] == "${{ secrets." + secret + " != '' }}"
    assert "missing" in step["run"] and step["run"].rstrip().endswith('[ "$missing" -eq 0 ] || exit 1')
    names = [s.get("name") for s in steps(workflow)]
    assert names.index("Validate environment configuration") < names.index("Configure AWS Credentials")
    assert load("deploy.yml")["jobs"]["deploy"]["env"] == {"ENVIRONMENT": "${{ inputs.environment }}"}


@pytest.mark.parametrize("name", ALL)
def test_no_expression_is_interpolated_into_run_scripts(name: str) -> None:
    """Contexts reach scripts through env only (script injection); a ${{ }} inside run: is a defect."""
    for step in steps(load(name)):
        run = step.get("run", "")
        assert not INTERPOLATION.search(run), f"{name}: expression in run of {step.get('name')}"


def test_nothing_in_the_deploy_workflows_hard_codes_dev_in_a_command() -> None:
    for step in steps(load("deploy.yml")):
        assert not re.search(r"--env dev\b|parameters/dev\.json", step.get("run", "")), step.get("name")


def test_prod_account_check_and_account_ids_stay_masked() -> None:
    step = next(s for s in steps(load("deploy.yml")) if s.get("name") == "Verify target AWS account")
    assert "$ENVIRONMENT GitHub environment" in step["run"]
    assert "::add-mask::$ACTUAL_ACCOUNT" in step["run"]


def test_ci_chart_job_validates_the_argo_cd_definitions() -> None:
    ci = load("ci.yml")
    chart_steps = ci["jobs"]["chart"]["steps"]
    runs = "\n".join(step.get("run", "") for step in chart_steps)
    assert "helm lint gitops/root" in runs and "for env in dev prod" in runs
    assert "gitops/root/values-${env}.yaml" in runs and "gitops/tests/fixtures/config/eks/${env}/values.yaml" in runs
    guard = next(s for s in chart_steps if "pytest gitops/tests" in s.get("run", ""))
    assert "-rs" in guard["run"] and "skipped" in guard["run"] and "exit 1" in guard["run"]
    assert "ruff check --config src/scheduler/pyproject.toml gitops/tests" in runs
    assert "ruff format --config src/scheduler/pyproject.toml --check gitops/tests" in runs
    assert "mypy --config-file src/scheduler/pyproject.toml gitops/tests" in runs


def test_ci_checks_the_migrations_sql_and_types_the_script() -> None:
    ci = load("ci.yml")
    iac_steps = ci["jobs"]["iac"]["steps"]
    iac_runs = "\n".join(step.get("run", "") for step in iac_steps)
    check = next(s for s in iac_steps if s.get("name") == "Migrations contain only transactional SQL")
    assert check["run"].strip() == "python scripts/check_migrations_sql.py"
    assert "continue-on-error" not in check
    assert "scripts/redaction.py scripts/release_record.py scripts/argocd_inputs.py scripts/tests" in iac_runs


# --------------------------------------------------------------------------- Argo CD path (spec 002, I5.3)
TOKEN_ACTION = "actions/create-github-app-token"
RECORD_JOBS = ("record-controller", "record-release")
STATUS_JOBS = ("status-platform", "status-calculator")


def test_the_recording_lane_runs_in_one_group_per_configuration_repository() -> None:
    jobs = load("deploy.yml")["jobs"]
    lane = jobs["gitops"]
    assert lane["uses"] == "./.github/workflows/deploy-gitops.yml" and lane["needs"] == "deploy"
    group = lane["concurrency"]
    assert group["cancel-in-progress"] is False
    # one repository per environment: the group carries it, so the runs of one environment stay serialized
    assert "config_repository" in group["group"] and "github_organization" in group["group"]
    assert "environment" not in group["group"]
    assert jobs["finish"]["needs"] == "gitops"
    assert set(lane["secrets"]) == {"ROLE_ARN", "AWS_ACCOUNT_ID", "GITOPS_APP_PRIVATE_KEY"}
    assert lane["secrets"] != "inherit"


def test_the_gitops_app_credentials_are_read_only_in_jobs_that_declare_an_environment() -> None:
    reads = re.compile(r"\b(?:vars\.GITOPS_APP_ID|secrets\.GITOPS_APP_PRIVATE_KEY)\b")
    for name in ALL:
        for job_name, job in load(name).get("jobs", {}).items():
            if reads.search(json.dumps({key: value for key, value in job.items() if key != "secrets"})):
                assert "environment" in job, (
                    f"{name}: job {job_name} reads the GitOps App credentials without an environment"
                )
            if "uses" in job and "GITOPS_APP_ID" in json.dumps(job):
                pytest.fail(
                    f"{name}: job {job_name} hands the App id to a called workflow; it is an environment variable"
                )


def test_the_gitops_app_key_is_declared_and_passed_by_name_never_inherited() -> None:
    key = "GITOPS_APP_PRIVATE_KEY"
    # deploy.yml also serves the prod dry run, which never receives the key (C6): it stays optional there
    optional_for_the_dry_run = {"deploy.yml"}
    readers: set[str] = set()
    for name in ALL:
        workflow = load(name)
        declared = (triggers(workflow).get("workflow_call") or {}).get("secrets") or {}
        if re.search(rf"secrets\.{key}\b", (WORKFLOWS / name).read_text(encoding="utf-8")) and declared:
            readers.add(name)
            assert key in declared, f"{name}: workflow_call reads the App key without declaring it"
            required = (declared[key] or {}).get("required") is True
            assert required != (name in optional_for_the_dry_run), f"{name}: unexpected required flag on the App key"
        for job_name, job in workflow.get("jobs", {}).items():
            assert job.get("secrets") != "inherit", f"{name}: job {job_name} uses secrets: inherit"
    assert readers == {"deploy.yml", "deploy-gitops.yml"}
    passing = {
        (name, job_name)
        for name in ALL
        for job_name, job in load(name).get("jobs", {}).items()
        if isinstance(job.get("secrets"), dict) and key in job["secrets"]
    }
    assert passing == {
        ("deploy-dev.yml", "deploy"),
        ("deploy-prod.yml", "apply"),
        ("deploy.yml", "gitops"),
    }
    for name, job_name in passing:
        assert load(name)["jobs"][job_name]["secrets"][key] == f"${{{{ secrets.{key} }}}}"


def test_the_lane_orders_record_wait_record_wait() -> None:
    jobs = load("deploy-gitops.yml")["jobs"]
    assert list(jobs) == ["record-controller", "status-platform", "record-release", "status-calculator"]
    assert jobs["status-platform"]["needs"] == "record-controller"
    assert (
        jobs["record-release"]["needs"] == "status-platform"
    )  # a failed platform wait stops before the release is recorded
    assert jobs["status-calculator"]["needs"] == "record-release"
    platform = jobs["status-platform"]["steps"][-1]["run"]
    calculator = jobs["status-calculator"]["steps"][-1]["run"]
    assert "--app platform" in platform and "needs.record-controller.outputs" in str(
        jobs["status-platform"]["steps"][-1]
    )
    assert "--app calculator" in calculator and "needs.record-release.outputs" in str(
        jobs["status-calculator"]["steps"][-1]
    )


@pytest.mark.parametrize("job", RECORD_JOBS)
def test_recording_jobs_have_no_permission_and_a_pinned_token_action(job: str) -> None:
    workflow = load("deploy-gitops.yml")
    assert workflow["permissions"] == {}
    spec = workflow["jobs"][job]
    assert spec["permissions"] == {}
    assert spec["environment"] == "${{ inputs.environment }}"  # the same GitHub environment as the deployment
    token = next(step for step in spec["steps"] if step.get("uses", "").startswith(TOKEN_ACTION))
    assert SHA_PINNED.match(token["uses"])
    assert token["with"]["private-key"] == "${{ secrets.GITOPS_APP_PRIVATE_KEY }}"
    guard = spec["steps"][[s.get("uses", "") for s in spec["steps"]].index(token["uses"]) - 1]
    assert "GITOPS_APP_PRIVATE_KEY" in guard["run"] and "exit 1" in guard["run"]  # a clear message before the action
    assert guard["env"] == {"GITOPS_APP_PRIVATE_KEY_SET": "${{ secrets.GITOPS_APP_PRIVATE_KEY != '' }}"}
    assert token["with"]["repositories"] == "${{ inputs.config_repository }}"  # the token reaches one repository
    assert token["with"]["permission-contents"] == "write"
    clones = [step for step in spec["steps"] if step.get("uses", "").startswith("actions/checkout")]
    assert [c["with"]["repository"] for c in clones] == [
        "${{ inputs.github_organization }}/${{ inputs.config_repository }}"
    ]
    assert clones[0]["with"]["persist-credentials"] is False
    record = next(step for step in spec["steps"] if "release_record.py" in step.get("run", ""))
    assert record["env"]["GITOPS_TOKEN"] == "${{ steps.app.outputs.token }}"


def test_the_private_key_appears_only_in_the_token_step_and_never_in_run() -> None:
    for name in ALL:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        for step in steps(load(name)):
            holds = "GITOPS_APP_PRIVATE_KEY" in str(step.get("env", "")) + str(step.get("with", "")) + step.get(
                "run", ""
            )
            if name == "deploy-gitops.yml" and step.get("uses", "").startswith(TOKEN_ACTION):
                assert str(step["with"]).count("GITOPS_APP_PRIVATE_KEY") == 1 and "run" not in step
            elif name == "deploy-gitops.yml" and step.get("name") == "Check that the GitHub App key is present":
                assert set(step["env"]) == {"GITOPS_APP_PRIVATE_KEY_SET"} and "${{" not in step["run"]
            elif name == "deploy.yml" and step.get("name") == "Check the Argo CD inputs":
                assert "GITOPS_APP_PRIVATE_KEY_SET" in str(step["env"]) and "GITOPS_APP_PRIVATE_KEY" not in step["run"]
            else:
                assert not holds, f"{name}: {step.get('name')}"
        assert "toJSON(secrets)" not in text


@pytest.mark.parametrize("name", ALL)
def test_no_workflow_inherits_secrets(name: str) -> None:
    workflow = load(name)
    assert "secrets: inherit" not in (WORKFLOWS / name).read_text(encoding="utf-8")
    for job in workflow["jobs"].values():
        assert job.get("secrets") != "inherit"


def test_status_jobs_wait_within_the_build_budget() -> None:
    import run_deploy_build as rdb

    workflow = load("deploy-gitops.yml")
    for key in ("PLATFORM_WAIT_SECONDS", "CALCULATOR_WAIT_SECONDS"):
        assert 0 < int(workflow["env"][key]) <= rdb.STATUS_TIMEOUT_MAX_SECONDS
    for job in STATUS_JOBS:
        spec = workflow["jobs"][job]
        assert spec["permissions"] == {"id-token": "write", "contents": "read"}
        assert "release_record" not in str(spec) and "GITOPS" not in str(spec)  # the status jobs never touch Git


def test_the_controller_version_is_one_exact_version_and_the_tools_are_kept_for_the_recording_jobs() -> None:
    keep = next(
        s for s in steps(load("deploy.yml")) if s.get("name") == "Keep the recording scripts for the recording jobs"
    )
    assert SHA_PINNED.match(keep["uses"]) and keep["if"] == "${{ !inputs.dry_run }}"
    assert set(keep["with"]["path"].split()) == {
        "scripts/release_record.py",
        "scripts/redaction.py",
        "chart-addons/aws-load-balancer-controller.version",
    }
    for job in RECORD_JOBS:
        download = load("deploy-gitops.yml")["jobs"][job]["steps"][0]
        assert (
            download["uses"].startswith("actions/download-artifact@")
            and download["with"]["name"] == keep["with"]["name"]
        )


def job_of(workflow: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
    return next(job for job in workflow["jobs"].values() if step in job.get("steps", []))


def test_account_and_identity_center_values_are_secrets_so_that_step_logs_mask_them() -> None:
    check = next(s for s in steps(load("deploy.yml")) if s.get("name") == "Check the Argo CD inputs")
    for name in ("ARGOCD_IDC_INSTANCE_ARN", "ARGOCD_CONNECTION_ARN", "ARGOCD_ADMIN_IDENTITY_ID"):
        assert check["env"][name] == "${{ secrets." + name + " }}"
    for text in ((WORKFLOWS / name).read_text(encoding="utf-8") for name in ALL):
        assert "vars.ARGOCD_IDC_INSTANCE_ARN" not in text and "vars.ARGOCD_CONNECTION_ARN" not in text


def test_a_canceled_waiting_run_leaves_nothing_recorded_and_no_later_job_runs() -> None:
    workflow = load("deploy.yml")
    lane, finish = workflow["jobs"]["gitops"], workflow["jobs"]["finish"]
    assert lane["concurrency"]["cancel-in-progress"] is False
    assert finish["needs"] == "gitops" and "always()" not in finish["if"]  # a canceled lane never reaches the alarms
    assert "Canceled" in (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")  # the behavior is documented in place


def test_the_controller_version_file_matches_the_policy_reference_and_the_values_header() -> None:
    version = (REPO / "chart-addons" / "aws-load-balancer-controller.version").read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\n", version)
    exact = version.strip()
    cluster = (REPO / "templates" / "cluster.yaml").read_text(encoding="utf-8")
    assert f"reference policy v{exact}" in cluster
    values = (REPO / "chart-addons" / "aws-load-balancer-controller.values.yaml").read_text(encoding="utf-8")
    assert f"aws-load-balancer-controller {exact}, app v{exact}" in values.splitlines()[0]
    gitops = load("deploy-gitops.yml")
    assert "LBC_CHART_VERSION" not in gitops["env"]
    record = next(s for s in gitops["jobs"]["record-controller"]["steps"] if "release_record.py" in s.get("run", ""))
    assert "tools/chart-addons/aws-load-balancer-controller.version" in record["run"]
    keep = next(
        s for s in steps(load("deploy.yml")) if s.get("name") == "Keep the recording scripts for the recording jobs"
    )
    assert "chart-addons/aws-load-balancer-controller.version" in keep["with"]["path"]


def test_the_status_jobs_do_not_persist_credentials_and_outlast_the_build_queue() -> None:
    jobs = load("deploy-gitops.yml")["jobs"]
    for name in STATUS_JOBS:
        checkout = next(s for s in jobs[name]["steps"] if s.get("uses", "").startswith("actions/checkout"))
        assert checkout["with"]["persist-credentials"] is False
        assert jobs[name]["timeout-minutes"] >= 40  # the helper waits up to 45 minutes for a queued build


def test_the_summary_says_the_load_balancer_address_is_new() -> None:
    step = next(s for s in steps(load("deploy.yml")) if s.get("name") == "Deployment summary")
    assert "load balancer address is new" in step["run"] and "shared-resources" in step["run"]
