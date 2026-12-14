#!/usr/bin/env bash
# Registers the environment with Argo CD without putting a stack value in Git (spec 002, I4.4, security review M2).
# Run by the deployment build project (DEPLOY_COMMAND=register) from the verified source archive, with the kubeconfig
# already written by the buildspec. The environment carries only names (stacks derive from the context, the Region
# code and the environment; parameters are named). The script reads every value itself, validates it and fails before
# any cluster change naming the missing value (never its content), then applies, idempotently and in this order:
#   namespaces (with Pod Security labels), ClusterRoles and bindings, Roles and bindings, the cluster Secret, the
#   AppProjects, the notifications ConfigMap and the root Application, which carries the stack values as Helm parameters.
# The order and the namespaces below mirror gitops/tests/register_order.py (scripts/tests/test_argocd_register.py
# fails when they differ). Argo CD never creates a namespace: no CreateNamespace in any Application.
#
# Environment (non-secret names): ENV_TYPE, CONTEXT, REGION_CODE, CLUSTER_NAME, REPOSITORY_URI, AWS_REGION,
#   TAG_REPO_NAME (this repository), GITHUB_ORGANIZATION, CONFIG_REPOSITORY_NAME, SOURCE_COMMIT (40 hex, the commit of
#   this repository that the root chart is read from), CONNECTION_PARAMETER (SSM name of the baseline connection ARN),
#   WEB_ORIGIN, COGNITO_USER_POOL_ID, COGNITO_APP_CLIENT_ID (plain values),
#   optional WAF_ACL_PARAMETER (SSM name of the web ACL ARN; prod only). Only values that carry the account id are
#   read by name from SSM.
# Commands are never traced, no value is printed, rendered files only in a temporary folder removed on exit.
set -euo pipefail

# Same content as REGISTER_STEPS in gitops/tests/register_order.py: "<step>|<files under gitops/>"
REGISTER_STEPS=(
  "namespaces|"
  "cluster-rbac|rbac/read.yaml rbac/cluster.yaml rbac/operator.yaml"
  "namespaced-rbac|rbac/calculator.yaml rbac/platform.yaml"
  "cluster-secret|cluster/cluster-secret.yaml"
  "app-projects|projects/default.yaml projects/root.yaml projects/calculator.yaml projects/platform.yaml"
  "notifications|notifications/argocd-notifications-cm.yaml"
  "root-application|"
)
# Same content as NAMESPACES in gitops/tests/register_order.py: "<namespace> <label>=<value>..."
NAMESPACES=(
  "calculator pod-security.kubernetes.io/enforce=restricted pod-security.kubernetes.io/audit=restricted pod-security.kubernetes.io/warn=restricted"
  "aws-load-balancer-controller pod-security.kubernetes.io/enforce=baseline pod-security.kubernetes.io/audit=restricted pod-security.kubernetes.io/warn=restricted"
)
# Releases of the old Helm path, in any state (--all: also pending and uninstalling): Argo CD must be their only owner
# (the Cluster Autoscaler release is not listed)
OLD_RELEASES=("calculator" "aws-load-balancer-controller")

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
gitops_dir="${GITOPS_DIR:-${script_dir}/../gitops}"

fail() {
  echo "argocd_register: $*" >&2
  exit 1
}

# Every line of state goes through the redaction filter before it is printed
emit() {
  python3 "${script_dir}/redaction.py"
}

require() {
  local name
  for name in "$@"; do
    [ -n "${!name:-}" ] || fail "environment variable ${name} is required"
  done
}

work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
chmod 700 "$work_dir"

# ---------------------------------------------------------------- 1. inputs and the old-path guard
require ENV_TYPE CONTEXT REGION_CODE CLUSTER_NAME REPOSITORY_URI TAG_REPO_NAME GITHUB_ORGANIZATION \
  CONFIG_REPOSITORY_NAME SOURCE_COMMIT CONNECTION_PARAMETER WEB_ORIGIN \
  COGNITO_USER_POOL_ID COGNITO_APP_CLIENT_ID
region="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
[ -n "$region" ] || fail "AWS_REGION is required"
[[ "$ENV_TYPE" =~ ^(dev|prod)$ ]] || fail "ENV_TYPE must be dev or prod"
[[ "$SOURCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || fail "SOURCE_COMMIT must be a full commit id of 40 lower-case hex digits"
[[ "$GITHUB_ORGANIZATION" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}$ ]] || fail "GITHUB_ORGANIZATION has an unexpected format"
[[ "$CONFIG_REPOSITORY_NAME" =~ ^[A-Za-z0-9._-]{1,100}$ ]] || fail "CONFIG_REPOSITORY_NAME has an unexpected format"
[[ "$TAG_REPO_NAME" =~ ^[A-Za-z0-9._-]{1,100}$ ]] || fail "TAG_REPO_NAME has an unexpected format"
[[ "$WEB_ORIGIN" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || fail "WEB_ORIGIN must be an https origin without a path"
[[ "$COGNITO_USER_POOL_ID" =~ ^[a-z0-9-]+_[A-Za-z0-9]+$ ]] || fail "COGNITO_USER_POOL_ID has an unexpected format"
[[ "$COGNITO_APP_CLIENT_ID" =~ ^[a-z0-9]+$ ]] || fail "COGNITO_APP_CLIENT_ID has an unexpected format"
for name in CONNECTION_PARAMETER WAF_ACL_PARAMETER; do
  [[ -z "${!name:-}" || "${!name}" =~ ^/[A-Za-z0-9_./-]+$ ]] || fail "${name} must be an SSM parameter name"
done
[ -d "$gitops_dir/rbac" ] || fail "the gitops folder is not part of the verified source archive"

existing="$(helm list --all-namespaces --all --short)" || fail "cannot list the Helm releases"
for release in "${OLD_RELEASES[@]}"; do
  if printf '%s\n' "$existing" | grep -qx -- "$release"; then
    fail "a Helm release named ${release} exists: run Destroy DEV first (Argo CD must be the only owner)"
  fi
done

# ---------------------------------------------------------------- 2. read and validate every value (no cluster change yet)
stack_prefix="stk-${REGION_CODE}-${CONTEXT}-eks"
declare -A values=()

ARN='^arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:[0-9]{12}:.+$'
HOST='^[A-Za-z0-9.-]+$'

# aws_read <aws arguments>: prints the value; on failure the AWS error goes to stderr through the filter (it carries no
# value), so an AccessDenied is told apart from a value that does not exist
aws_read() {
  local errors="${work_dir}/aws-error.txt"
  aws "$@" 2> "$errors" || {
    emit < "$errors" >&2
    return 1
  }
}

# take_output <key> <unit> <output> <pattern> [optional]: a stack output; a missing required one names the key only
take_output() {
  local key="$1" unit="$2" output="$3" pattern="$4" optional="${5:-}" value
  if ! value="$(aws_read cloudformation describe-stacks --stack-name "${stack_prefix}-${unit}-${ENV_TYPE}" \
    --query "Stacks[0].Outputs[?OutputKey=='${output}'].OutputValue | [0]" --output text)"; then
    [ -n "$optional" ] && return 0
    fail "value ${key} could not be read (the AWS error is above)"
  fi
  if [ -z "$value" ] || [ "$value" = "None" ]; then
    [ -n "$optional" ] && return 0
    fail "value ${key} is missing (output ${output} of the ${unit} stack)"
  fi
  [[ "$value" =~ $pattern ]] || fail "value ${key} has an unexpected format"
  values["$key"]="$value"
}

# take_parameter <key> <ssm name> <pattern> [optional]: an SSM parameter
take_parameter() {
  local key="$1" name="$2" pattern="$3" optional="${4:-}" value
  if ! value="$(aws_read ssm get-parameter --name "$name" --query Parameter.Value --output text)"; then
    [ -n "$optional" ] && return 0
    fail "value ${key} could not be read (the AWS error is above)"
  fi
  if [ -z "$value" ] || [ "$value" = "None" ]; then
    [ -n "$optional" ] && return 0
    fail "value ${key} is missing (SSM parameter ${name})"
  fi
  [[ "$value" =~ $pattern ]] || fail "value ${key} has an unexpected format"
  values["$key"]="$value"
}

# Stack values of the calculator release: the keys of stack.* in gitops/root/values.yaml
values["image.repository"]="$REPOSITORY_URI"
[[ "${values["image.repository"]}" =~ ^[A-Za-z0-9./:_-]+$ ]] || fail "value image.repository has an unexpected format"
take_output app.alertsTopicArn security AlertsTopicArn "$ARN"
take_output app.appSecretArn database AppSecretArn "$ARN"
take_output app.masterSecretArn database MasterSecretArn "$ARN"
take_output cursor.secretArn database CursorSecretArn "$ARN"
take_output app.dbHost database ProxyEndpoint "$HOST"
take_output app.dbInstanceHost database EndpointAddress "$HOST"
take_output app.dbName database DbName '^[A-Za-z0-9_]+$'
take_output ingress.securityGroupId network AlbSecurityGroupId '^sg-[0-9a-f]+$'
take_output ingest.queueUrl storage IngestQueueUrl '^https://sqs\.[a-z0-9-]+\.amazonaws\.com/[0-9]{12}/[A-Za-z0-9_-]+$'
take_output ingest.bucketName storage IngestBucketName '^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$'
take_output ingress.accessLogs.bucket storage AlbLogBucketName '^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$' optional
take_parameter ingress.certificateArn "/${CONTEXT}/${ENV_TYPE}/api-certificate-arn" "$ARN"
values["app.allowedOrigin"]="$WEB_ORIGIN"
values["auth.userPoolId"]="$COGNITO_USER_POOL_ID"
values["auth.appClientId"]="$COGNITO_APP_CLIENT_ID"
[ -z "${WAF_ACL_PARAMETER:-}" ] || take_parameter ingress.wafAclArn "$WAF_ACL_PARAMETER" "$ARN" optional

# Values of the registration itself (not stack.* parameters)
take_output vpcId network VpcId '^vpc-[0-9a-f]+$'
take_output clusterArn cluster ClusterArn "$ARN"
take_output capabilityRoleArn argocd RoleArn "$ARN"
take_parameter connectionArn "$CONNECTION_PARAMETER" \
  '^arn:aws[a-z-]*:(codeconnections|codestar-connections):[a-z0-9-]+:[0-9]{12}:connection/[0-9a-f-]{36}$'
connection_pattern='^arn:aws[a-z-]*:[a-z-]+:([a-z0-9-]+):([0-9]{12}):connection/([0-9a-f-]{36})$'
[[ "${values[connectionArn]}" =~ $connection_pattern ]] || fail "value connectionArn has an unexpected format"
repository_base="https://codeconnections.${BASH_REMATCH[1]}.amazonaws.com/git-http/${BASH_REMATCH[2]}/${BASH_REMATCH[1]}/${BASH_REMATCH[3]}/${GITHUB_ORGANIZATION}"

# Placeholders of the manifests under gitops/ (the render step substitutes exactly these five from the environment, never from argv)
export CLUSTER_NAME
export CLUSTER_ARN="${values[clusterArn]}"
export THIS_REPO_URL="${repository_base}/${TAG_REPO_NAME}.git"
export CONFIG_REPO_URL="${repository_base}/${CONFIG_REPOSITORY_NAME}.git"
export CAPABILITY_ROLE_ARN="${values[capabilityRoleArn]}"

# ---------------------------------------------------------------- 3. render and apply in the fixed order
# shellcheck disable=SC2016 # the Python source is passed as one literal argument; nothing must expand
render_manifest='
import os, sys
from string import Template
names = ("CLUSTER_NAME", "CLUSTER_ARN", "THIS_REPO_URL", "CONFIG_REPO_URL", "CAPABILITY_ROLE_ARN")
text = open(sys.argv[1], encoding="utf-8").read()
open(sys.argv[2], "w", encoding="utf-8", newline="\n").write(Template(text).substitute({n: os.environ[n] for n in names}))
'

# The root Application as JSON (valid YAML): this repository's root chart at SOURCE_COMMIT plus the configuration repository
# as the "values" source; the stack values arrive as parameters of the Application, never from Git.
# shellcheck disable=SC2016 # same: a literal Python program
root_application='
import json, os, sys
env = os.environ["ENV_TYPE"]
parameters = [
    {"name": "repoUrl", "value": os.environ["THIS_REPO_URL"], "forceString": True},
    {"name": "clusterName", "value": os.environ["CLUSTER_NAME"], "forceString": True},
    {"name": "vpcId", "value": os.environ["REGISTER_VPC_ID"], "forceString": True},
]
prefix = "STACKVALUE__"
for key in sorted(k for k in os.environ if k.startswith(prefix)):
    parameters.append({"name": "stack." + key[len(prefix):].replace("__", "."), "value": os.environ[key], "forceString": True})
application = {
    "apiVersion": "argoproj.io/v1alpha1",
    "kind": "Application",
    "metadata": {"name": "root-eks-" + env, "namespace": "argocd"},
    "spec": {
        "project": "root",
        "destination": {"name": os.environ["CLUSTER_NAME"], "namespace": "argocd"},
        "sources": [
            {
                "repoURL": os.environ["THIS_REPO_URL"],
                "targetRevision": os.environ["SOURCE_COMMIT"],
                "path": "gitops/root",
                "helm": {"valueFiles": ["values-" + env + ".yaml", "$values/eks/" + env + "/values.yaml"], "parameters": parameters},
            },
            {"repoURL": os.environ["CONFIG_REPO_URL"], "targetRevision": "HEAD", "ref": "values"},
        ],
        "syncPolicy": {"automated": {"prune": True, "selfHeal": True}},
    },
}
json.dump(application, open(sys.argv[1], "w", encoding="utf-8", newline="\n"))
'

apply_file() {
  kubectl apply -f "$1" 2>&1 | emit
}

apply_namespaces() {
  local entry namespace label file
  for entry in "${NAMESPACES[@]}"; do
    read -r namespace labels <<< "$entry"
    file="${work_dir}/namespace-${namespace}.yaml"
    {
      echo "apiVersion: v1"
      echo "kind: Namespace"
      echo "metadata:"
      echo "  name: ${namespace}"
      echo "  labels:"
      for label in $labels; do
        echo "    ${label%%=*}: ${label#*=}"
      done
    } > "$file"
    apply_file "$file"
  done
}

apply_root_application() {
  local file="${work_dir}/root-application.json" key
  for key in "${!values[@]}"; do
    case "$key" in
      vpcId | clusterArn | capabilityRoleArn | connectionArn) ;;
      *) export "STACKVALUE__${key//./__}=${values[$key]}" ;;
    esac
  done
  REGISTER_VPC_ID="${values[vpcId]}" SOURCE_COMMIT="$SOURCE_COMMIT" python3 -c "$root_application" "$file"
  apply_file "$file"
}

for entry in "${REGISTER_STEPS[@]}"; do
  step="${entry%%|*}"
  files="${entry#*|}"
  echo "Applying ${step}"
  case "$step" in
    namespaces) apply_namespaces ;;
    root-application) apply_root_application ;;
    *)
      for relative in $files; do
        rendered="${work_dir}/$(basename "$relative")"
        python3 -c "$render_manifest" "${gitops_dir}/${relative}" "$rendered" || fail "cannot render ${relative}"
        apply_file "$rendered"
      done
      ;;
  esac
done
echo "Registered ${CLUSTER_NAME} with Argo CD: root-eks-${ENV_TYPE} applied"
