# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Workflow files and stages of the pipeline page: one stage is one job of .github/workflows (or a part of a long job).

Each task names the YAML steps it covers; build.py checks them against the real workflow files.
"""

from typing import Any


def task(t: str, do: str, steps: str | list[str], i: str | None = None, always: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {"t": t, "do": do, "steps": steps if isinstance(steps, list) else [steps]}
    if i:
        d["if"] = i
    if always:
        d["always"] = True
    return d


def stage(file: str, job: str, name: str, meta: str, summary: str, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    return dict(file=file, job=job, name=name, meta=meta, summary=summary, tasks=tasks)


CI = "concurrency ci-<workflow>-<ref>, a newer run cancels the older"
DOCK = "the Dockerfile exists"
NDRY = "not a dry run"
DM = "ubuntu-latest, 120 min, environment: dev|prod, inputs: ignore_nat_window, dry_run"
XM = "ubuntu-latest, 120 min, environment: dev, concurrency deploy-dev (shared with Deploy DEV)"
CFN = "dev is owned by CloudFormation"
GR = "ubuntu-latest, 10 min, environment: dev|prod, no permissions; concurrency gitops-<org>-<config repo>"
GS = "ubuntu-latest, 40 min, environment: dev|prod, OIDC; concurrency gitops-<org>-<config repo>"
stages = {
    "ci_iac": stage(
        "ci.yml",
        "iac",
        "IaC and scripts",
        "ubuntu-latest, 15 min, Python 3.14; " + CI,
        "Checks every CloudFormation/SAM template, the deployment scripts and the two Lambda functions. No AWS access.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14 with the pip cache.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Install pinned tools",
                "Installs the dev requirements, cfn-lint, SAM CLI, helm (SHA-256 checked) and shellcheck.",
                ["Install tooling (pinned)", "Install helm (pinned, checksum verified) and shellcheck"],
            ),
            task(
                "Run shellcheck",
                "Lints every scripts/*.sh; any finding fails the job.",
                "Shellcheck (deployment scripts)",
            ),
            task(
                "Run cfn-lint",
                "Checks every templates/*.yaml against the us-east-2 resource rules.",
                "cfn-lint (every template)",
            ),
            task(
                "Run sam validate",
                "Runs sam validate --lint on every template, with the dev and then the prod configuration.",
                "SAM validate (lint), dev and prod",
            ),
            task(
                "Test scripts and templates",
                "Runs pytest in scripts/tests: deploy driver, guards, parameters and template rules.",
                "Deployment scripts and template tests",
            ),
            task(
                "Check migration SQL",
                "check_migrations_sql.py fails on SQL that cannot run in one transaction (CONCURRENTLY, VACUUM, BEGIN, COMMIT...), naming file and line.",
                "Migrations contain only transactional SQL",
            ),
            task(
                "Test scheduler and rotation",
                "Runs pytest in src/scheduler, then installs the rotation requirements and runs pytest in src/rotation; coverage under 85 percent fails either.",
                [
                    "NAT scheduler tests (coverage at least 85 percent)",
                    "Rotation function tests (coverage at least 85 percent)",
                ],
            ),
            task(
                "Run ruff and mypy",
                "Lint, format check and types on the rotation function, then on the scheduler and the listed deployment scripts.",
                ["Ruff and mypy on the rotation function", "Ruff and mypy on the scheduler and the deployment scripts"],
            ),
        ],
    ),
    "ci_core": stage(
        "ci.yml",
        "python-core",
        "Python core",
        "ubuntu-latest, 20 min, PostgreSQL 17.11 service; " + CI,
        "Checks the backend code (src/backend/calculator_core) with a real throwaway PostgreSQL.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14; PostgreSQL is already healthy on port 5432.",
                ["Checkout Repository", "Setup Python"],
            ),
            task("Install dependencies", "Installs the pinned dev requirements.", "Install dependencies (pinned)"),
            task("Run ruff", "Lint and format check.", "Ruff (lint and format)"),
            task("Run mypy strict", "Strict type check.", "Mypy (strict)"),
            task(
                "Check layering", "lint-imports fails when a layer imports one it must not.", "Layering (import-linter)"
            ),
            task(
                "Run tests",
                "Runs pytest against PostgreSQL; coverage under 85 percent fails.",
                "Tests (coverage at least 85 percent, PostgreSQL service)",
            ),
            task(
                "Refuse skipped database tests",
                "Runs only the postgres tests again; fails if any was skipped or none passed.",
                "Fail if the PostgreSQL tests were skipped",
            ),
            task("Run pip check", "Fails on conflicting dependencies.", "Consistent dependencies (pip check)"),
            task(
                "Run pip-audit",
                "Fails on any known vulnerability of the runtime requirements, whatever its severity.",
                "Audit runtime dependencies (pip-audit)",
            ),
        ],
    ),
    "ci_chart": stage(
        "ci.yml",
        "chart",
        "Helm chart",
        "ubuntu-latest, 15 min; " + CI,
        "Lints and render-tests the application chart and the Argo CD definitions (spec 002) with placeholder values.",
        [
            task("Check out, set up Python", "Gets the code and Python 3.14.", ["Checkout Repository", "Setup Python"]),
            task("Install test tools", "Installs scripts/requirements-dev.txt.", "Install tooling (pinned)"),
            task(
                "Install helm",
                "Downloads helm v3.22.0 and checks its SHA-256.",
                "Install helm (pinned, checksum verified)",
            ),
            task(
                "Lint chart",
                "helm lint with values-dev and values-prod; prod also gets a placeholder web ACL.",
                "Helm lint (dev and prod)",
            ),
            task(
                "Lint Argo CD root chart",
                "helm lint of gitops/root with values-dev and values-prod and fictitious deploy-time values; prod also gets a placeholder web ACL.",
                "Helm lint of the Argo CD root chart (dev and prod)",
            ),
            task(
                "Run chart tests",
                "Runs pytest in chart/tests; a skipped test also fails the job.",
                "Chart tests (helm on PATH, none skipped)",
            ),
            task(
                "Run Argo CD definition tests",
                "Runs pytest in gitops/tests (root chart, projects, RBAC, notifications, register order); a skipped test also fails the job.",
                "Argo CD definition tests (helm on PATH, none skipped)",
            ),
            task(
                "Run ruff and mypy",
                "Lint, format and types on the chart tests, then on the Argo CD definition tests.",
                ["Ruff and mypy on the chart tests", "Ruff and mypy on the Argo CD definition tests"],
            ),
        ],
    ),
    "ci_image": stage(
        "ci.yml",
        "image",
        "Container image",
        "ubuntu-latest, 20 min, needs python-core; linux/arm64 under QEMU; " + CI,
        "Builds the image and runs it on the runner. Nothing is pushed to a registry.",
        [
            task("Check out code", "Gets the code.", "Checkout Repository"),
            task(
                "Look for the Dockerfile",
                "Sets present=true or false; without src/backend/Dockerfile the rest is skipped with a notice.",
                "Check that the Dockerfile exists",
            ),
            task(
                "Set up QEMU and Buildx",
                "Lets the x86 runner build and run arm64 images.",
                ["Set up QEMU (arm64)", "Set up Docker Buildx"],
                DOCK,
            ),
            task(
                "Build image",
                "docker buildx build --load; the CA trust bundle is built by src/rotation/package_bundle.py.",
                "Build the image",
                DOCK,
            ),
            task(
                "Check non-root user",
                "Runs id in the image; it must be uid 10001 and gid 10001.",
                "The image runs as uid 10001 and gid 10001 (non-root)",
                DOCK,
            ),
            task(
                "Check dispatcher",
                "An unknown command must exit 2 with the usage; ingest without settings must exit 1 and name the problem.",
                "The dispatcher refuses unknown commands and an unconfigured worker",
                DOCK,
            ),
            task(
                "Check /health",
                "Starts the add service with a read-only filesystem; /health must answer 200 within about 60 seconds.",
                "The service starts and answers /health",
                DOCK,
            ),
            task(
                "Stop container",
                "Removes the container, also after a failure.",
                "Stop the container",
                "always, when the Dockerfile exists",
                True,
            ),
        ],
    ),
    "d_guard": stage(
        "deploy.yml",
        "deploy",
        "Guards and login",
        DM,
        "Stops before any change when the branch, configuration, Argo CD inputs, account or hour is wrong.",
        [
            task(
                "Check environment and branch",
                "Accepts dev (any branch) or prod from main only.",
                "Refuse unsupported environments and prod outside main",
            ),
            task("Check out code", "Gets the code.", "Checkout Repository"),
            task(
                "Check configuration",
                "Needs AWS_REGION, the two Cognito variables, WebOrigin in parameters/<env>.json and the 3 secrets; reads the organization, configuration repository and parameter names of the registration.",
                "Validate environment configuration",
            ),
            task(
                "Set up Python and tools",
                "Python 3.14, dev requirements, cfn-lint and SAM CLI.",
                ["Setup Python", "Install tooling (pinned)"],
            ),
            task(
                "Check Argo CD inputs",
                "argocd_inputs.py check names the first missing or malformed input, never its value: Identity Center instance and Region, admin identity, GitHub App id and key, and WafAclParameterName in prod. No AWS call yet.",
                "Check the Argo CD inputs",
            ),
            task(
                "Log in to AWS (OIDC)",
                "Assumes the deployment role of the environment; no stored keys.",
                "Configure AWS Credentials",
            ),
            task(
                "Check AWS account",
                "Compares the caller account with the secret AWS_ACCOUNT_ID; a difference stops the run.",
                "Verify target AWS account",
            ),
            task(
                "Resolve Argo CD connection",
                "argocd_inputs.py resolve reads the connection ARN from the baseline SSM parameter (or the fallback secret), checks its format, masks it and hands it to the stack step.",
                "Resolve the Argo CD connection",
            ),
            task(
                "Check NAT hours",
                "nat_window.py: dev may start 08:00-20:30 Panama, or any time with keep-up true or ignore_nat_window. prod always passes.",
                "NAT window preflight",
            ),
        ],
    ),
    "d_stacks": stage(
        "deploy.yml",
        "deploy",
        "Owner, stacks, add-ons",
        DM,
        "Plan mode checks change sets and executes nothing; real mode deploys security through argocd, then the Cluster Autoscaler.",
        [
            task(
                "Check IaC owner",
                "iac_owner_guard.py: stops unless free or owned by CloudFormation; unreadable also stops. No Terraform state is configured today.",
                "Owner guard (CloudFormation only)",
            ),
            task(
                "Package rotation function",
                "Builds .build/rotation/db-rotation.zip with the CA bundle.",
                "Package the rotation function",
            ),
            task(
                "Check Kubernetes version",
                "eks_latest_version.py fails unless KubernetesVersion is the newest in standard support.",
                "Check the Kubernetes version (plan only)",
                "dry run only",
            ),
            task(
                "Dry-run change sets",
                "Creates each change set up to argocd, applies the removal/replacement guard and deletes it again. The alarms stack is not included.",
                "Dry run of the stacks, change sets without executing (plan only)",
                "dry run only",
            ),
            task(
                "Deploy stacks",
                "security, network, registry, scheduler*, database, rotation, cluster, deploy, bastion*, storage, argocd (*dev only). Guard before each execute; a failed Argo CD capability stops here with its redacted reason; dev turns the NAT up; prod sets termination protection.",
                "Deploy the stacks (security through argocd)",
                NDRY,
            ),
            task(
                "Install Cluster Autoscaler",
                "CodeBuild (command addons) runs helm_addons.sh: only the Cluster Autoscaler now (chart SHA-256 checked, helm --atomic; temporary until spec 003). prod stops on an unaccepted version skew.",
                "Install the cluster add-ons (CodeBuild, command addons)",
                NDRY,
            ),
        ],
    ),
    "d_image": stage(
        "deploy.yml",
        "deploy",
        "Image",
        DM,
        "Builds the arm64 image and pushes it with an immutable tag. All steps run only in a real deployment.",
        [
            task(
                "Set up QEMU and Buildx",
                "Lets the x86 runner build arm64.",
                ["Set up QEMU (arm64)", "Set up Docker Buildx"],
                NDRY,
            ),
            task(
                "Log in to ECR",
                "Reads the repository from the registry stack, sets the tag <commit>-<run id> and logs docker in.",
                "Log in to the image registry (ECR)",
                NDRY,
            ),
            task(
                "Build and push image",
                "Pushes the image and fails unless the ECR digest equals the build digest; the digest is a job output.",
                "Build and push the image (immutable tag, digest)",
                NDRY,
            ),
        ],
    ),
    "d_register": stage(
        "deploy.yml",
        "deploy",
        "Register with Argo CD",
        DM,
        "Registers the environment with Argo CD by names; no stack value goes to Git. Nothing here runs helm or kubectl for the calculator: Argo CD deploys it.",
        [
            task(
                "Check commit is pushed",
                "The commit of the checkout must exist in this repository on GitHub: Argo CD reads the root chart from it.",
                "Check that the archived commit exists in the repository",
                NDRY,
            ),
            task(
                "Read and check values",
                "CodeBuild (command register) runs argocd_register.sh: refuses if an old Helm release calculator or aws-load-balancer-controller exists, then reads every stack output and SSM parameter it needs and checks its format, before any cluster change.",
                "Register the environment with Argo CD (CodeBuild, command register)",
                NDRY,
            ),
            task(
                "Apply registration in order",
                "Same build: namespaces with Pod Security labels, cluster and namespaced RBAC, the cluster Secret, the AppProjects, the notifications ConfigMap, then the root Application root-eks-<env> with the stack values as Helm parameters.",
                "Register the environment with Argo CD (CodeBuild, command register)",
                NDRY,
            ),
            task(
                "Keep recording scripts",
                "Uploads release_record.py, redaction.py and the controller version file as an artifact (1 day) for the recording jobs.",
                "Keep the recording scripts for the recording jobs",
                NDRY,
            ),
        ],
    ),
    "g_ctrl": stage(
        "deploy-gitops.yml",
        "record-controller",
        "Record controller version",
        GR,
        "Writes the AWS Load Balancer Controller chart version to eks/<env>/values.yaml of the configuration repository. No AWS access, no permission of this repository.",
        [
            task(
                "Get recording scripts",
                "Downloads the artifact of deploy.yml; this job has no checkout of this repository.",
                "Get the recording scripts",
            ),
            task(
                "Mint GitHub App token",
                "Fails with the secret name when the App key is missing. A token of one hour, contents write on the configuration repository only.",
                [
                    "Check that the GitHub App key is present",
                    "Mint a token for the configuration repository (one hour)",
                ],
            ),
            task(
                "Clone configuration repository",
                "Clones it with that token, without keeping credentials.",
                "Clone the configuration repository",
            ),
            task(
                "Record controller version",
                "release_record.py --mode controller: one commit and push (one rebase and retry); equal values mean no commit. Outputs the configuration commit.",
                "Record the controller version",
            ),
        ],
    ),
    "g_plat": stage(
        "deploy-gitops.yml",
        "status-platform",
        "Wait for platform",
        GS,
        "Waits until Argo CD has synced the recorded commit and the platform Application (the load balancer controller) is Healthy. A failure stops before the release is recorded.",
        [
            task(
                "Check out, set up Python",
                "Gets the code (no stored credentials) and Python 3.14.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Log in to AWS (OIDC)", "Assumes the deployment role of the environment.", "Configure AWS Credentials"
            ),
            task("Check AWS account", "A different account stops the run.", "Verify target AWS account"),
            task(
                "Wait for platform app",
                "CodeBuild (command status) runs argocd_status.sh: the root Application reports the configuration commit as Synced, then platform is Synced and Healthy, within 600 s. On failure it prints the redacted sync state, health and events.",
                "Wait for the platform Application (CodeBuild, command status)",
            ),
        ],
    ),
    "g_rel": stage(
        "deploy-gitops.yml",
        "record-release",
        "Record the release",
        GR,
        "Writes the image digest and the chart commit to eks/<env>/values.yaml of the configuration repository. No AWS access.",
        [
            task(
                "Get recording scripts",
                "Downloads the artifact of deploy.yml.",
                "Get the recording scripts",
            ),
            task(
                "Mint GitHub App token",
                "Fails with the secret name when the App key is missing. A token of one hour, contents write on the configuration repository only.",
                [
                    "Check that the GitHub App key is present",
                    "Mint a token for the configuration repository (one hour)",
                ],
            ),
            task(
                "Clone configuration repository",
                "Clones it with that token, without keeping credentials.",
                "Clone the configuration repository",
            ),
            task(
                "Record the release",
                "release_record.py --mode release: image digest and chart commit; prod only from main. One commit and push; outputs the configuration commit.",
                "Record the release",
            ),
        ],
    ),
    "g_calc": stage(
        "deploy-gitops.yml",
        "status-calculator",
        "Wait for calculator",
        GS,
        "Waits until Argo CD has synced the release (migration hook first) and the calculator is Healthy, then publishes the load balancer address.",
        [
            task(
                "Check out, set up Python",
                "Gets the code (no stored credentials) and Python 3.14.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Log in to AWS (OIDC)", "Assumes the deployment role of the environment.", "Configure AWS Credentials"
            ),
            task("Check AWS account", "A different account stops the run.", "Verify target AWS account"),
            task(
                "Wait for calculator app",
                "CodeBuild (command status) runs argocd_status.sh: root Synced at the commit, then calculator Synced and Healthy within 900 s (the PreSync migrate Job runs first). On failure it prints the state, the failed migration log and events, redacted.",
                "Wait for the calculator Application (CodeBuild, command status)",
            ),
            task(
                "Publish API registration",
                "Same build: waits up to 5 minutes for the Ingress address, then writes and tags the dns-name and hosted-zone-id parameters of the shared edge in SSM.",
                "Wait for the calculator Application (CodeBuild, command status)",
            ),
        ],
    ),
    "f_finish": stage(
        "deploy.yml",
        "finish",
        "Alarms and summary",
        "ubuntu-latest, 40 min, environment: dev|prod, needs gitops; real runs only",
        "Deploys the last stack, alarms, once Argo CD has created the load balancer and target groups, then writes the next steps.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Log in to AWS (OIDC)", "Assumes the deployment role of the environment.", "Configure AWS Credentials"
            ),
            task("Check AWS account", "A different account stops the run.", "Verify target AWS account"),
            task(
                "Find alarm targets",
                "Finds the node group, load balancer and target groups by tag, enables the group metric and builds the weekly reminder text.",
                "Discover the alarm dimensions and build the reminder",
            ),
            task(
                "Deploy alarms stack",
                "cfn_deploy.py --only alarms, with the same change set guard.",
                "Deploy the alarms stack",
            ),
            task(
                "Write next steps",
                "Summary: run Deploy DEV in shared-resources (new address), confirm the SNS e-mail; failed-sync notices of Argo CD go to the same topic.",
                "Deployment summary",
                "success",
            ),
        ],
    ),
    "x_guard": stage(
        "destroy-dev.yml",
        "destroy",
        "Guards and owner",
        XM,
        "Checks the branch, the typed name, the configuration, the account and what owns dev. Nothing is changed.",
        [
            task("Check out code", "Gets the code.", "Checkout Repository"),
            task(
                "Check branch and confirm text",
                "Only from develop; mode destroy needs the repository name typed in confirm.",
                "Validate the request",
            ),
            task(
                "Check configuration",
                "Needs AWS_REGION and the secrets ROLE_ARN and AWS_ACCOUNT_ID; in mode destroy also ARGOCD_IDC_REGION and BaselineConnectionParameterName in parameters/dev.json, which the leftover check needs.",
                "Validate environment configuration",
            ),
            task("Set up Python", "Python 3.14.", "Setup Python"),
            task("Log in to AWS (OIDC)", "Assumes the dev deployment role.", "Configure AWS Credentials"),
            task("Check AWS account", "A different account stops the run.", "Verify target AWS account"),
            task(
                "Detect owner",
                "iac_owner_guard.py detect: cloudformation or none; both or unreadable fails closed.",
                "Detect the deployed owner",
            ),
            task(
                "Report owner",
                "Prints the detected owner (information only); owner terraform would stop here, but no Terraform state is configured today.",
                "Owner of dev",
            ),
            task(
                "Report nothing deployed",
                "Writes that dev is empty in the summary.",
                "Nothing is deployed",
                "owner is none",
            ),
        ],
    ),
    "x_run": stage(
        "destroy-dev.yml",
        "destroy",
        "Plan and destroy",
        XM,
        "Always lists what would go; removes it only in mode destroy, then checks for leftovers. The configuration repository and the baseline connection are never touched.",
        [
            task(
                "Plan destruction",
                "Lists each stack in reverse order (resources, what is retained, what blocks a delete) and the unregister steps. Read-only.",
                "Plan the destruction (CloudFormation)",
                CFN,
            ),
            task(
                "Unregister from Argo CD",
                "NAT up, then one CodeBuild build (command unregister) per step of argocd_unregister.sh: root (no cascade), calculator (cascade; waits for its load balancer), then a wait of up to 20 min for load balancer, target groups and security groups, autoscaler, platform (fails while any Ingress exists), leftovers.",
                "Destroy (CloudFormation)",
                "mode is destroy and " + CFN,
            ),
            task(
                "Delete stacks",
                "Removes the SSM registration, deletes the argocd stack first, then the others in reverse order: protection off, empty buckets/ECR, delete, wait. Last: RDS Proxy log group.",
                "Destroy (CloudFormation)",
                "mode is destroy and " + CFN,
            ),
            task(
                "Write closing notice",
                "Reminds to run Deploy DEV in shared-resources and set API_WEIGHT_EKS to 0.",
                "Closing notice for the owner",
                "mode is destroy and " + CFN,
            ),
            task(
                "Check for leftovers",
                "post_destroy_check.py: up to 4 passes, 60 s apart, also the Argo CD capability, role, rule, queue, alarm, access entry and Identity Center application. Exit 0 clean, 1 left, 2 read failed, 3 INCOMPLETE.",
                "Verify nothing is left behind",
                "mode is destroy",
            ),
        ],
    ),
    "k_nat": stage(
        "keep-nat.yml",
        "keep-nat",
        "Keep NAT (dev)",
        "ubuntu-latest, 10 min, environment: dev, concurrency keep-nat-dev",
        "Writes one SSM parameter that the NAT scheduler reads before the 22:00 shutdown.",
        [
            task(
                "Check configuration",
                "Needs AWS_REGION and the secrets ROLE_ARN and AWS_ACCOUNT_ID.",
                "Validate environment configuration",
            ),
            task("Log in to AWS (OIDC)", "Assumes the dev deployment role.", "Configure AWS Credentials"),
            task("Check AWS account", "A different account stops the run.", "Verify target AWS account"),
            task(
                "Write keep-up setting",
                "put-parameter --overwrite sets /oecalc/dev/eks/nat-keep-up to true or false and writes the message in the summary. It does not check first that the parameter exists.",
                "Write the keep-up setting",
            ),
        ],
    ),
    "r_scan": stage(
        "custom-rules-scan.yml",
        "custom-rules-scan",
        "Custom rules scan",
        "ubuntu-latest, 15 min; runs the rules tool of nubesegura-checkov-custom-rules at v1.2.1 (pinned by commit)",
        "Scans templates/ with only the organization custom Checkov controls of the target environment and blocks on a failure without a valid exception. No AWS access; no deploy workflow waits for it.",
        [
            task(
                "Check out this repository",
                "Gets this repository into app/, without keeping the credentials.",
                "Check out this repository",
            ),
            task(
                "Check out rules (read token)",
                "Clones the private rules repository at the pinned commit of v1.2.1 with the secret CHECKOV_RULES_READ_TOKEN; a missing or invalid token fails here.",
                "Check out the rules",
            ),
            task("Set up Python 3.12", "Python 3.12 with the pip cache of the rules requirements.", "Set up Python"),
            task(
                "Install Checkov 3.4.12",
                "pip install of the requirements of the rules repository (Checkov 3.4.12).",
                "Install Checkov",
            ),
            task(
                "Resolve the environment",
                "custom_scan resolve-env: on a pull request the target branch decides, on a push the pushed branch. develop = dev, main = prod. Another branch would use dev with a notice, but these triggers only start on develop and main.",
                "Resolve the environment",
            ),
            task(
                "Scan with env controls only",
                "custom_scan scan runs Checkov on templates/ with only the custom controls of the environment (dev: SC-AWS-S3-001, 003; prod: 001 to 004); built-in checks do not run. 003 and 004 are Terraform only, so here 001 and 002 match the two buckets of storage.yaml. A file Checkov cannot parse stops the scan with an error.",
                "Scan with the custom rules",
            ),
            task(
                "Match central exceptions",
                "A FAILED result, or a REJECTED-SKIP (an inline Checkov skip is not accepted), becomes EXCEPTED only with a valid entry in exceptions.yaml of the rules repository at the pinned commit; an expired entry blocks again.",
                "Scan with the custom rules",
            ),
            task(
                "Write summary, give verdict",
                "Job summary with the rules version, branch, environment and PASSED / FAILED / EXCEPTED / REJECTED-SKIP counts; any FAILED or REJECTED-SKIP left fails the job. No applicable control or no matching resource is green.",
                "Scan with the custom rules",
            ),
        ],
    ),
}
files = {
    "ci.yml": {
        "role": "Quality gates: templates, scripts, backend, chart and image. It never touches AWS.",
        "triggers": [
            "every pull request",
            "push to any branch or tag (no paths filter)",
            "called by deploy-dev.yml and deploy-prod.yml",
        ],
    },
    "deploy-dev.yml": {
        "role": "Entry point of dev: runs CI, then the deployment.",
        "triggers": ["manual (input ignore_nat_window); no push trigger on purpose"],
    },
    "deploy-prod.yml": {
        "role": "Entry point of prod: CI, a dry-run plan, then the real deployment. Only from main.",
        "triggers": ["push to main", "manual, effective from main only"],
    },
    "deploy.yml": {
        "role": "The reusable deployment for dev and prod: job deploy (guards, stacks, image, Argo CD registration), job gitops (calls deploy-gitops.yml), job finish (alarms). A dry run runs only deploy.",
        "triggers": ["called by deploy-dev.yml (once) and deploy-prod.yml (dry run, then real)"],
    },
    "deploy-gitops.yml": {
        "role": "Records into the configuration repository and waits for Argo CD: controller version, platform, release, calculator. One concurrency group per configuration repository (dev and prod share it).",
        "triggers": ["called by deploy.yml (job gitops), real runs only"],
    },
    "destroy-dev.yml": {
        "role": "Manual teardown of dev: plan by default, typed confirmation to destroy. prod has no destroy workflow.",
        "triggers": ["manual (inputs mode, confirm), from develop only"],
    },
    "keep-nat.yml": {
        "role": "Keeps the dev NAT gateway up past 22:00 Panama, or restores the schedule.",
        "triggers": ["manual (input keep)"],
    },
    "custom-rules-scan.yml": {
        "role": "Organization custom Checkov rules on templates/: runs the rules tool of the rules repository at v1.2.1. Separate from the deploys: nothing waits for it; it blocks a merge only if it is a required status check.",
        "triggers": ["pull request to develop or main", "push to develop or main"],
    },
}
