#!/usr/bin/env bash
# Installs or upgrades the Cluster Autoscaler with Helm. Run by the deployment build project (DEPLOY_COMMAND=addons)
# from the verified source archive, with the kubeconfig of the cluster already written by the buildspec.
#
# TEMPORARY EXCEPTION (spec 002, item IB-07): this is the only release that the build project still installs. Argo CD
# owns the calculator, the AWS Load Balancer Controller and its operator RBAC; this script never touches them. The
# whole path ends with spec 003 (Karpenter or EKS Auto Mode replaces the Cluster Autoscaler).
#
# Inputs, all from the environment of the build (non-secret):
#   CLUSTER_NAME, KUBERNETES_VERSION, ENV_TYPE, AWS_REGION (or AWS_DEFAULT_REGION)
#   ALLOW_AUTOSCALER_MINOR_SKEW   "true" accepts an autoscaler whose minor differs from the cluster's
#
# The chart version is pinned together with the SHA-256 of the chart archive: the archive is pulled, checked
# and installed from the local file, so a changed or replaced chart in the repository fails here.
# CA_CHART_SHA256 exists only so that tests can use a fake archive; the build never sets it.
#
# Compatibility with the Kubernetes version of the cluster (checked against the upstream releases on 2026-10-08):
#   Cluster Autoscaler chart 9.59.0 with image v1.36.1: the newest published release; v1.37.0 is not
#     published yet. The guard below stops the install on a cluster of another minor unless it is accepted.
set -euo pipefail

CA_CHART_NAME="cluster-autoscaler"
CA_CHART_REPO="https://kubernetes.github.io/autoscaler"
CA_CHART_VERSION="9.59.0"
CA_CHART_SHA256="${CA_CHART_SHA256:-90276dafe65cf5d4328ef8313baf6cfb9d130683e0c9f3c28a03b4d8a9ed8f6e}"

NAMESPACE="kube-system"
HELM_TIMEOUT="10m"

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
values_dir="${ADDONS_VALUES_DIR:-${script_dir}/../chart-addons}"

fail() {
  echo "helm_addons: $*" >&2
  exit 1
}

require() {
  local name
  for name in "$@"; do
    [ -n "${!name:-}" ] || fail "environment variable ${name} is required"
  done
}

require CLUSTER_NAME KUBERNETES_VERSION ENV_TYPE
region="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
[ -n "$region" ] || fail "AWS_REGION is required"

# "1.37" or "1.37.4" -> "1.37"; "v1.36.1" -> "1.36"
minor_of() {
  local version="${1#v}"
  local major="${version%%.*}"
  local rest="${version#*.}"
  echo "${major}.${rest%%.*}"
}

# The autoscaler image comes from the values file (single source of truth for the tag).
autoscaler_tag="$(sed -n 's/^  tag: *"\{0,1\}\([^" ]*\)"\{0,1\} *$/\1/p' "${values_dir}/cluster-autoscaler.values.yaml" | head -n 1)"
[ -n "$autoscaler_tag" ] || fail "no image tag found in cluster-autoscaler.values.yaml"

install_autoscaler=true
if [ "$(minor_of "$KUBERNETES_VERSION")" != "$(minor_of "$autoscaler_tag")" ]; then
  if [ "${ALLOW_AUTOSCALER_MINOR_SKEW:-false}" = "true" ]; then
    echo "WARNING: Cluster Autoscaler ${autoscaler_tag} runs on Kubernetes ${KUBERNETES_VERSION} (minor skew accepted by the owner)"
  elif [ "$ENV_TYPE" = "prod" ]; then
    # prod must never run without autoscaling by accident (HPA would leave pods Pending): stop before any install
    fail "Cluster Autoscaler ${autoscaler_tag} does not match Kubernetes ${KUBERNETES_VERSION} and the environment is prod; bump the pinned chart and image to the matching release (task 6.2) or set AllowAutoscalerMinorSkew=true after the owner accepts the skew. Nothing was installed"
  else
    install_autoscaler=false
    echo "NOTICE: Cluster Autoscaler ${autoscaler_tag} does not match Kubernetes ${KUBERNETES_VERSION}; skipping it until the matching release is installed (task 6.2) or AllowAutoscalerMinorSkew is true"
  fi
fi

work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT

# pull_chart <name> <repo> <version> <sha256>: downloads the chart archive and checks its SHA-256
pull_chart() {
  local name="$1" repo="$2" version="$3" sha256="$4" archive actual
  helm pull "$name" --repo "$repo" --version "$version" --destination "$work_dir"
  archive="${work_dir}/${name}-${version}.tgz"
  [ -f "$archive" ] || fail "chart archive ${archive} was not created"
  actual="$(sha256sum "$archive" | cut -d ' ' -f 1)"
  [ "$actual" = "$sha256" ] || fail "checksum of ${name} ${version} is ${actual}, expected ${sha256}"
}

if [ "$install_autoscaler" = "true" ]; then
  pull_chart "$CA_CHART_NAME" "$CA_CHART_REPO" "$CA_CHART_VERSION" "$CA_CHART_SHA256"
  helm upgrade --install "$CA_CHART_NAME" "${work_dir}/${CA_CHART_NAME}-${CA_CHART_VERSION}.tgz" \
    --namespace "$NAMESPACE" \
    --atomic --timeout "$HELM_TIMEOUT" \
    --values "${values_dir}/cluster-autoscaler.values.yaml" \
    --set-string "autoDiscovery.clusterName=${CLUSTER_NAME}" \
    --set-string "awsRegion=${region}"
  echo "Summary: installed ${CA_CHART_NAME} ${CA_CHART_VERSION} (image ${autoscaler_tag})"
else
  echo "Summary: ${CA_CHART_NAME} PENDING the release matching Kubernetes ${KUBERNETES_VERSION} (task 6.2)"
fi
