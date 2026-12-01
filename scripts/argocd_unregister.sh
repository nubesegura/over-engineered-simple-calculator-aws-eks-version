#!/usr/bin/env bash
# Removes what Argo CD and the registration put in the cluster, one step per build (spec 002, I6.1, requirements 13.1,
# 13.2 and 13.5). Run by the deployment build project (DEPLOY_COMMAND=unregister) from the verified source archive, with
# the kubeconfig already written by the buildspec.
#
#   argocd_unregister.sh --step root|calculator|autoscaler|platform|leftovers
#
# Steps (the destroy starts one build for each, in this order, and stops at the first failure):
#   root        deletes the root Application without cascade: the calculator and platform Applications stay;
#   calculator  deletes the calculator Application with cascade and waits until its workloads, its Ingress and its target
#               group bindings (the load balancer and the target groups) are gone. Without the capability (or without the
#               Argo CD resource definitions) it deletes the Ingress objects itself, waits for the load balancer to go and
#               then removes the Argo CD finalizers of the Application;
#   autoscaler  uninstalls the Cluster Autoscaler release (the temporary exception of scripts/helm_addons.sh, item IB-07);
#   platform    refuses to run while any Ingress object exists (an orphan load balancer would remain), then deletes the
#               platform Application and waits until the controller is gone. Without the capability the finalizers are
#               removed and the controller Deployments are deleted here, because nothing else would delete them;
#   leftovers   reports and removes the AppProjects, the cluster Secret and the cluster RBAC that register applied, and
#               deletes the calculator and aws-load-balancer-controller namespaces (register creates them; Argo CD does not
#               own them), which also removes the hook objects and the namespaced RBAC.
# A part that does not exist is skipped with a note, so every step succeeds on an environment that never had Argo CD.
# On the time limit of the step the script prints what is still present (redacted) and exits non-zero. Only a "NotFound"
# answer of the cluster reads as gone: any other error of kubectl or of the capability lookup fails the step.
# The capability counts as missing when it does not exist or is DELETING, FAILED or DELETE_FAILED; in any other state
# (CREATING, UPDATING) the step fails and the destroy is run again later.
#
# The configuration repository and the baseline connection are never touched: nothing here reads or writes them.
# Environment: ENV_TYPE, CLUSTER_NAME, CONTEXT, REGION_CODE (all from the project). Optional: UNREGISTER_TIMEOUT_SECONDS
# (1200: the build project allows 30 minutes in total and the installation of the tools and the kubeconfig take about 3
# before the script starts), POLL_SECONDS (10). Commands are never traced and only object names are printed, through scripts/redaction.py.
set -euo pipefail

TIMEOUT_SECONDS="${UNREGISTER_TIMEOUT_SECONDS:-1200}"
POLL_SECONDS="${POLL_SECONDS:-10}"
ARGOCD_NAMESPACE="argocd"
CRD="applications.argoproj.io"
AUTOSCALER_RELEASE="cluster-autoscaler"
AUTOSCALER_NAMESPACE="kube-system"
# Same content as NAMESPACES in gitops/tests/register_order.py (scripts/tests/test_argocd_unregister.py fails when they differ)
NAMESPACES=("calculator" "aws-load-balancer-controller")
# Same objects as the files under gitops/ that register applies (the test derives them from the files):
# "<kind>|<name>" in the argocd namespace or cluster-wide. The built-in default AppProject and the notifications
# ConfigMap belong to the capability and go with it.
APPROJECTS=("calculator" "platform" "root")
CLUSTER_ROLES=("oecalc-argocd-cluster" "oecalc-argocd-read" "oecalc-operator-argocd-read")

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() {
  echo "argocd_unregister: $*" >&2
  exit 1
}

# Every line of state goes through the redaction filter before it is printed
emit() {
  python3 "${script_dir}/redaction.py"
}

step=""
while [ $# -gt 0 ]; do
  case "$1" in
    --step) step="${2:-}" ;;
    *) fail "usage: argocd_unregister.sh --step root|calculator|autoscaler|platform|leftovers" ;;
  esac
  [ $# -ge 2 ] || fail "usage: argocd_unregister.sh --step root|calculator|autoscaler|platform|leftovers"
  shift 2
done
[[ "$step" =~ ^(root|calculator|autoscaler|platform|leftovers)$ ]] ||
  fail "--step must be root, calculator, autoscaler, platform or leftovers"
for name in ENV_TYPE CLUSTER_NAME CONTEXT REGION_CODE; do
  [ -n "${!name:-}" ] || fail "environment variable ${name} is required"
done
[[ "$ENV_TYPE" =~ ^(dev|prod)$ ]] || fail "ENV_TYPE must be dev or prod"
[[ "$TIMEOUT_SECONDS" =~ ^[0-9]{1,5}$ ]] || fail "UNREGISTER_TIMEOUT_SECONDS must be a number of seconds"
[[ "$POLL_SECONDS" =~ ^[0-9]{1,3}$ ]] || fail "POLL_SECONDS must be a number of seconds"

root_app="root-eks-${ENV_TYPE}"
capability_name="ekscp-${REGION_CODE}-${CONTEXT}-argocd-${ENV_TYPE}"
work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
chmod 700 "$work_dir"
deadline=$((SECONDS + TIMEOUT_SECONDS))

# A cluster that does not answer must never read as "nothing is installed"
kubectl get namespace kube-system -o name > /dev/null 2>&1 || fail "the cluster does not answer"

# The Argo CD resource definitions exist only while the capability does (or did and left them)
has_crd() {
  local errors="${work_dir}/crd-error.txt"
  if kubectl get crd "$CRD" -o name > /dev/null 2> "$errors"; then
    return 0
  fi
  grep -q "NotFound" "$errors" || fail "cannot read the Argo CD resource definitions: $(emit < "$errors")"
  return 1
}

# read_names <kubectl arguments...>: prints the object names of "kubectl <arguments> -o name"; only NotFound (or a kind
# that the cluster does not know) reads as nothing, any other error fails. Callers inside $(...) end with "|| exit 1".
read_names() {
  local errors="${work_dir}/read-error.txt"
  if kubectl "$@" -o name --ignore-not-found 2> "$errors"; then
    return 0
  fi
  grep -qE "NotFound|doesn't have a resource type" "$errors" || fail "cannot read the cluster: $(emit < "$errors")"
  return 0
}

# CAPABILITY_STATE: the status of the capability, MISSING when it does not exist (a missing cluster included)
read_capability_state() {
  local errors="${work_dir}/capability-error.txt"
  if CAPABILITY_STATE="$(aws eks describe-capability --cluster-name "$CLUSTER_NAME" --capability-name "$capability_name" \
    --query capability.status --output text 2> "$errors")"; then
    return 0
  fi
  grep -q "ResourceNotFoundException" "$errors" || fail "cannot read the capability: $(emit < "$errors")"
  CAPABILITY_STATE="MISSING"
}

# argocd_managed: Argo CD is there and can run the finalizers of its Applications. A capability that is still being
# created or updated is neither: the step stops instead of removing finalizers while Argo CD reconciles.
argocd_managed() {
  has_crd || return 1
  read_capability_state
  case "$CAPABILITY_STATE" in
    ACTIVE) return 0 ;;
    MISSING | DELETING | FAILED | DELETE_FAILED) return 1 ;;
    *) fail "the capability is ${CAPABILITY_STATE}: wait until it is ACTIVE or deleted and run the destroy again" ;;
  esac
}

application_present() {
  local found
  found="$(read_names --namespace "$ARGOCD_NAMESPACE" get application "$1")" || exit 1
  [ -n "$found" ]
}

drop_finalizers() {
  kubectl --namespace "$ARGOCD_NAMESPACE" patch application "$1" --type merge -p '{"metadata":{"finalizers":null}}' 2>&1 | emit
}

# remaining_in <namespace> <kind>...: object names of those kinds still in the namespace
remaining_in() {
  local namespace="$1" kind
  shift
  for kind in "$@"; do
    read_names --namespace "$namespace" get "$kind"
  done
}

# wait_gone <label> <function>: polls until the function prints nothing; on the time limit prints what is left and fails
wait_gone() {
  local label="$1" check="$2" left
  while true; do
    left="$("$check")"
    if [ -z "$left" ]; then
      echo "${label}: nothing is left"
      return 0
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "Still present after ${TIMEOUT_SECONDS} seconds:" >&2
      printf '%s\n' "$left" | emit >&2
      fail "${label} did not finish in ${TIMEOUT_SECONDS} seconds"
    fi
    sleep "$POLL_SECONDS"
  done
}

left_calculator() {
  if has_crd && application_present calculator; then echo "application/calculator"; fi
  remaining_in calculator deployments ingresses targetgroupbindings.elbv2.k8s.aws
}

left_platform() {
  if has_crd && application_present platform; then echo "application/platform"; fi
  remaining_in aws-load-balancer-controller deployments
}

left_root() {
  if application_present "$root_app"; then echo "application/${root_app}"; fi
}

left_ingress() {
  remaining_in calculator ingresses targetgroupbindings.elbv2.k8s.aws
}

delete_application() {
  kubectl --namespace "$ARGOCD_NAMESPACE" delete application "$1" --wait=false --ignore-not-found 2>&1 | emit
}

# ---------------------------------------------------------------- steps
step_root() {
  if ! has_crd; then
    echo "Argo CD resource definitions are not installed: nothing to remove (skipped)"
    return 0
  fi
  if ! application_present "$root_app"; then
    echo "Application ${root_app} is not present (skipped)"
    return 0
  fi
  # Without cascade: the Applications that the root created stay until their own steps delete them
  drop_finalizers "$root_app"
  kubectl --namespace "$ARGOCD_NAMESPACE" delete application "$root_app" --cascade=orphan --wait=false \
    --ignore-not-found 2>&1 | emit
  wait_gone "root Application" left_root
  echo "Application ${root_app} deleted without cascade"
}

step_calculator() {
  if argocd_managed; then
    if application_present calculator; then
      delete_application calculator
    else
      echo "Application calculator is not present (skipped)"
    fi
    wait_gone "calculator" left_calculator
    return 0
  fi
  echo "Argo CD is not available: the Ingress objects are deleted here so that the controller removes the load balancer"
  kubectl --namespace calculator delete ingresses --all --wait=true --timeout="${TIMEOUT_SECONDS}s" \
    --ignore-not-found 2>&1 | emit || true
  wait_gone "load balancer of the calculator" left_ingress
  if has_crd && application_present calculator; then
    drop_finalizers calculator
    delete_application calculator
  fi
}

step_autoscaler() {
  local found
  found="$(helm list --namespace "$AUTOSCALER_NAMESPACE" --filter "^${AUTOSCALER_RELEASE}\$" --short)" ||
    fail "cannot list the releases of ${AUTOSCALER_NAMESPACE}"
  if [ -z "$found" ]; then
    echo "Release ${AUTOSCALER_RELEASE} is not installed in ${AUTOSCALER_NAMESPACE}: skipped"
    return 0
  fi
  helm uninstall "$AUTOSCALER_RELEASE" --namespace "$AUTOSCALER_NAMESPACE" --wait --timeout "${TIMEOUT_SECONDS}s" ||
    fail "cannot uninstall ${AUTOSCALER_RELEASE}"
  echo "${AUTOSCALER_RELEASE} removed from ${CLUSTER_NAME}"
}

step_platform() {
  local ingresses
  # The controller removes the load balancer of every Ingress: with one left its removal would orphan the load balancer
  ingresses="$(read_names get ingresses --all-namespaces)" || exit 1
  if [ -n "$ingresses" ]; then
    fail "Ingress objects still exist, the controller stays until their load balancers are gone: $(printf '%s' "$ingresses" | tr '\n' ' ' | emit)"
  fi
  if argocd_managed; then
    if application_present platform; then
      delete_application platform
    else
      echo "Application platform is not present (skipped)"
    fi
  else
    echo "Argo CD is not available: the finalizers are removed and the controller Deployments are deleted here"
    if has_crd && application_present platform; then
      drop_finalizers platform
      delete_application platform
    fi
    # Without the finalizer the delete of the Application does not cascade to what it installed
    kubectl --namespace aws-load-balancer-controller delete deployments --all --wait=true \
      --timeout="${TIMEOUT_SECONDS}s" --ignore-not-found 2>&1 | emit
  fi
  wait_gone "platform" left_platform
}

# remove_if_present <kind> <name> [kubectl arguments...]: reports the object when it exists, then deletes it
remove_if_present() {
  local kind="$1" name="$2" present
  shift 2
  present="$(read_names "$@" get "$kind" "$name")" || exit 1
  [ -n "$present" ] || return 0
  echo "Present: ${present}" | emit
  kubectl "$@" delete "$kind" "$name" --ignore-not-found 2>&1 | emit
}

step_leftovers() {
  local name kind present
  if has_crd; then
    for name in "${APPROJECTS[@]}"; do
      remove_if_present appproject "$name" --namespace "$ARGOCD_NAMESPACE"
    done
  else
    echo "Argo CD resource definitions are not installed: no AppProjects (skipped)"
  fi
  remove_if_present secret "cluster-${CLUSTER_NAME}" --namespace "$ARGOCD_NAMESPACE"
  for name in "${CLUSTER_ROLES[@]}"; do
    for kind in clusterrolebinding clusterrole; do
      remove_if_present "$kind" "$name"
    done
  done
  for name in "${NAMESPACES[@]}"; do
    present="$(read_names get namespace "$name")" || exit 1
    if [ -z "$present" ]; then
      echo "Namespace ${name} is not present (skipped)"
      continue
    fi
    echo "Present in ${name} (removed with the namespace):"
    remaining_in "$name" jobs networkpolicies serviceaccounts roles rolebindings | emit
    kubectl delete namespace "$name" --wait=false --ignore-not-found 2>&1 | emit
  done
  wait_gone "namespaces" left_namespaces
}

left_namespaces() {
  local name
  for name in "${NAMESPACES[@]}"; do
    read_names get namespace "$name"
  done
}

"step_${step}"
echo "Step ${step} finished for ${CLUSTER_NAME}"
