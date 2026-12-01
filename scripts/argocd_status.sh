#!/usr/bin/env bash
# Waits for an Argo CD Application to reach the recorded configuration and reports why it did not (spec 002, I4.3).
# Run by the deployment build project (DEPLOY_COMMAND=status) with the kubeconfig already written by the buildspec.
#
#   argocd_status.sh --app platform|calculator --revision <config commit, 40 hex> --timeout <seconds>
#
# Steps:
#   1. ask Argo CD to refresh the root Application and wait until it reports the expected commit of the
#      configuration repository and is Synced (the root renders the calculator and platform Applications);
#   2. refresh the Application and wait until it is Synced at the revisions its spec asks for and Healthy;
#   3. calculator only: wait for the Ingress address (ADDRESS_TIMEOUT_SECONDS, 300 by default). Without an address
#      the script fails and registers nothing. With one it publishes the load balancer DNS name and canonical hosted
#      zone id as SSM parameters under /<context>/<env>/api-backends/eks (the five mandatory tags are applied).
# On a timeout, a failed operation or a missing address the script prints the sync state and message, the health of
# every workload, the repository error when the source cannot be read, the log of a failed migration hook and the
# last events, all through scripts/redaction.py, and exits non-zero.
#
# Environment from the project: ENV_TYPE, CONTEXT, AWS_REGION, TAG_TEAM_OWNER, TAG_PROJECT_NAME, TAG_APP_NAME,
# TAG_REPO_NAME. Optional: POLL_SECONDS (10), ADDRESS_TIMEOUT_SECONDS (300), ADDRESS_POLL_SECONDS (10).
# Nothing here prints a value read from AWS: only names, counts and the redacted Argo CD state.
set -euo pipefail

POLL_SECONDS="${POLL_SECONDS:-10}"
ADDRESS_TIMEOUT_SECONDS="${ADDRESS_TIMEOUT_SECONDS:-300}"
ADDRESS_POLL_SECONDS="${ADDRESS_POLL_SECONDS:-10}"
ARGOCD_NAMESPACE="argocd"

# Start of this wait (UTC, same format as Argo CD timestamps): a Failed operation that finished before it is an old one
started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() {
  echo "argocd_status: $*" >&2
  exit 1
}

# Every line of state goes through the redaction filter before it is printed
emit() {
  python3 "${script_dir}/redaction.py"
}

usage() {
  fail "usage: argocd_status.sh --app platform|calculator --revision <40 hex> --timeout <seconds>"
}

app=""
revision=""
timeout=""
while [ $# -gt 0 ]; do
  case "$1" in
    --app) app="${2:-}" ;;
    --revision) revision="${2:-}" ;;
    --timeout) timeout="${2:-}" ;;
    *) usage ;;
  esac
  [ $# -ge 2 ] || usage
  shift 2
done
[[ "$app" =~ ^(platform|calculator)$ ]] || fail "--app must be platform or calculator"
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || fail "--revision must be a full commit id of 40 lower-case hex digits"
[[ "$timeout" =~ ^[0-9]{1,4}$ ]] || fail "--timeout must be a number of seconds"
for name in ENV_TYPE CONTEXT; do
  [ -n "${!name:-}" ] || fail "environment variable ${name} is required"
done
[[ "$ENV_TYPE" =~ ^(dev|prod)$ ]] || fail "ENV_TYPE must be dev or prod"
if [ "$app" = "calculator" ]; then
  for name in TAG_TEAM_OWNER TAG_PROJECT_NAME TAG_APP_NAME TAG_REPO_NAME; do
    [ -n "${!name:-}" ] || fail "environment variable ${name} is required"
  done
fi

root_app="root-eks-${ENV_TYPE}"
if [ "$app" = "calculator" ]; then workload_namespace="calculator"; else workload_namespace="aws-load-balancer-controller"; fi

# field <application> <jsonpath>: one field of an Application; empty when it is not set yet
field() {
  kubectl --namespace "$ARGOCD_NAMESPACE" get application "$1" -o "jsonpath=$2" 2> /dev/null || true
}

refresh() {
  kubectl --namespace "$ARGOCD_NAMESPACE" annotate application "$1" argocd.argoproj.io/refresh=hard --overwrite \
    > /dev/null 2>&1 || true
}

# operation_failed <application>: the operation of THIS wait ended in Failed or Error. A failure left by an earlier
# deploy stays in operationState until Argo CD starts the new sync, so it counts only when it finished at or after the
# start of this script (timestamps in UTC ISO form compare as text).
operation_failed() {
  local finished
  case "$(field "$1" '{.status.operationState.phase}')" in
    Failed | Error) ;;
    *) return 1 ;;
  esac
  finished="$(field "$1" '{.status.operationState.finishedAt}')"
  [ -n "$finished" ] && ! [[ "$finished" < "$started_at" ]]
}

# ---------------------------------------------------------------- failure report (all through the filter)
report() {
  {
    echo "Application ${app}: sync $(field "$app" '{.status.sync.status}'), health $(field "$app" '{.status.health.status}')"
    echo "Operation: $(field "$app" '{.status.operationState.phase}') $(field "$app" '{.status.operationState.message}')"
    echo "Root ${root_app}: sync $(field "$root_app" '{.status.sync.status}'), health $(field "$root_app" '{.status.health.status}')"
    echo "Conditions (a repository that cannot be read shows here):"
    field "$app" '{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}'
    field "$root_app" '{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}'
    echo "Health of each workload:"
    field "$app" '{range .status.resources[*]}{.kind}/{.name} {.health.status}{"\n"}{end}'
    failed_hooks="$(field "$app" '{range .status.operationState.syncResult.resources[*]}{.kind} {.name} {.hookPhase}{"\n"}{end}')"
    while read -r kind name phase; do
      if [ "$kind" = "Job" ] && [ "$phase" = "Failed" ] && [[ "$name" =~ ^[a-z0-9-]+$ ]]; then
        echo "Log of the failed hook Job ${name}:"
        kubectl --namespace "$workload_namespace" logs "job/${name}" --tail=200 2>&1 || true
      fi
    done <<< "$failed_hooks"
    echo "Last events:"
    kubectl --namespace "$workload_namespace" get events --sort-by=.lastTimestamp 2>&1 | tail -n 20 || true
  } 2>&1 | emit >&2
}

give_up() {
  echo "argocd_status: $1" >&2
  report
  exit 1
}

# ---------------------------------------------------------------- 1. the root reports the recorded commit
echo "Waiting up to ${timeout} seconds for ${root_app} to report the configuration commit and for ${app} to be Healthy"
refresh "$root_app"
deadline=$((SECONDS + timeout))
until
  case " $(field "$root_app" '{.status.sync.revisions[*]}') $(field "$root_app" '{.status.sync.revision}') " in
    *" ${revision} "*) [ "$(field "$root_app" '{.status.sync.status}')" = "Synced" ] ;;
    *) false ;;
  esac
do
  ! operation_failed "$root_app" || give_up "the sync of ${root_app} failed"
  if [ "$SECONDS" -ge "$deadline" ]; then
    reported="$(field "$root_app" '{.status.sync.revisions[*]}' | emit)"
    if [ -z "$reported" ] || [[ " ${reported} " == *" ${revision} "* ]]; then
      give_up "${root_app} did not report the expected configuration commit as Synced in ${timeout} seconds"
    fi
    give_up "${root_app} did not report the expected configuration commit in ${timeout} seconds; it reports a different one (${reported}), perhaps a later commit by another run: run the step again with the new commit"
  fi
  sleep "$POLL_SECONDS"
done
echo "${root_app} reports the expected configuration commit and is Synced"

# ---------------------------------------------------------------- 2. the application is Synced at its revisions and Healthy
refresh "$app"
until
  [ "$(field "$app" '{.status.sync.status}')" = "Synced" ] &&
    [ "$(field "$app" '{.status.sync.revisions[*]}')" = "$(field "$app" '{.spec.sources[*].targetRevision}')" ] &&
    [ "$(field "$app" '{.status.health.status}')" = "Healthy" ]
do
  ! operation_failed "$app" || give_up "the sync operation of ${app} failed"
  [ "$SECONDS" -lt "$deadline" ] || give_up "${app} is not Synced and Healthy after ${timeout} seconds"
  sleep "$POLL_SECONDS"
done
echo "${app} is Synced and Healthy"
[ "$app" = "calculator" ] || exit 0

# ---------------------------------------------------------------- 3. the load balancer address and its registration
alb_address=""
address_deadline=$((SECONDS + ADDRESS_TIMEOUT_SECONDS))
while true; do
  alb_address="$(kubectl --namespace calculator get ingress calculator-api \
    -o 'jsonpath={.status.loadBalancer.ingress[0].hostname}' 2> /dev/null || true)"
  [ -z "$alb_address" ] || break
  [ "$SECONDS" -lt "$address_deadline" ] || break
  sleep "$ADDRESS_POLL_SECONDS"
done
[ -n "$alb_address" ] || give_up "the ingress has no load balancer address after ${ADDRESS_TIMEOUT_SECONDS} seconds; nothing was registered"

[[ "$alb_address" =~ ^[A-Za-z0-9.-]+$ ]] || fail "the ingress address has an unexpected format; nothing was registered"
zone_id="$(aws elbv2 describe-load-balancers \
  --query "LoadBalancers[?DNSName=='${alb_address}'].CanonicalHostedZoneId | [0]" --output text)" ||
  fail "cannot read the load balancer"
{ [ -n "$zone_id" ] && [ "$zone_id" != "None" ]; } || fail "no load balancer matches the ingress address"
[[ "$zone_id" =~ ^Z[A-Z0-9]+$ ]] || fail "the canonical hosted zone id has an unexpected format"

registry_path="/${CONTEXT}/${ENV_TYPE}/api-backends/eks"
# publish <leaf> <value> <description>: overwrite the parameter, then tag it (put-parameter cannot tag an overwrite)
publish() {
  aws ssm put-parameter --name "${registry_path}/$1" --value "$2" --type String --overwrite \
    --description "$3" > /dev/null || fail "cannot write ${registry_path}/$1"
  aws ssm add-tags-to-resource --resource-type Parameter --resource-id "${registry_path}/$1" --tags \
    "Key=team-owner,Value=${TAG_TEAM_OWNER}" "Key=project-name,Value=${TAG_PROJECT_NAME}" \
    "Key=app-name,Value=${TAG_APP_NAME}" "Key=repo-name,Value=${TAG_REPO_NAME}" "Key=env-type,Value=${ENV_TYPE}" \
    > /dev/null || fail "cannot tag ${registry_path}/$1"
}
publish dns-name "$alb_address" "DNS name of the EKS API load balancer"
publish hosted-zone-id "$zone_id" "Canonical hosted zone id of the EKS API load balancer"
echo "Registered ${registry_path}/dns-name and ${registry_path}/hosted-zone-id"
echo "NEXT STEP: the load balancer address is new; deploy shared-resources again so that Route 53 reads the registration"
