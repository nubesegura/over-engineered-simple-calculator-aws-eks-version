# gitops

Argo CD definitions of the EKS capability (spec 002). Nothing here is applied from Git: the files hold
`${PLACEHOLDER}` values and the `register` step of the deployment build project (CodeBuild, inside the VPC) renders
them at deploy time with values it reads from the stacks and SSM parameters, so no account number, repository address
or ARN is committed.

| Folder | Content | Rendered and applied by |
|---|---|---|
| `projects/` | AppProjects `root`, `calculator`, `platform` and the locked `default` | `register` |
| `cluster/` | cluster Secret (name and ARN of the cluster) | `register` |
| `rbac/` | deployment RBAC `oecalc-argocd-read`, `-calculator`, `-platform`, `-cluster`, the bastion read role `oecalc-operator-argocd-read` (get, list, watch on Applications and AppProjects for the group `calc-operator-readonly`) and bindings | `register` |
| `notifications/` | `argocd-notifications-cm` (events to the EventBridge default bus) | `register` |
| `tests/` | manifest tests, run offline with `python -m pytest gitops/tests` | CI |

Placeholders: `CLUSTER_NAME`, `CLUSTER_ARN`, `THIS_REPO_URL`, `CONFIG_REPO_URL` (CodeConnections addresses, they contain
the account) and `CAPABILITY_ROLE_ARN` (subject group `eks-access-entry:<role ARN>`). The event contract shared with the
rule of `templates/argocd.yaml` is in `tests/event_contract.py`.

## Namespaces and apply order of `register`

The Applications do not create namespaces (no `CreateNamespace`, no `managedNamespaceMetadata`) and the `calculator`
project has no cluster-wide kind: `register` creates the namespaces `calculator` and `aws-load-balancer-controller`
with their Pod Security labels (`tests/register_order.py`, `NAMESPACES`) before anything else. The order in which
`register` applies the manifests is `REGISTER_STEPS` in the same file, checked by `tests/test_register_order.py`:

1. namespaces with Pod Security labels
2. ClusterRoles and ClusterRoleBindings (`rbac/read.yaml`, `rbac/cluster.yaml`, `rbac/operator.yaml`)
3. namespaced Roles and RoleBindings (`rbac/calculator.yaml`, `rbac/platform.yaml`)
4. cluster Secret (`cluster/cluster-secret.yaml`)
5. AppProjects (`default`, `root`, `calculator`, `platform`)
6. notifications ConfigMap
7. root Application (rendered from `root/`)

A Role or RoleBinding fails in a missing namespace, and the RBAC and the projects must exist before the root
Application is applied.

## RBAC notes

`oecalc-argocd-cluster` has no `escalate`: it holds the rules of the controller ClusterRole (chart 3.6.0) and of
`calc-operator-nodes-readonly` itself and keeps `bind` by name. `oecalc-argocd-platform` holds what the controller
leader-election Role grants instead of `bind` and `escalate`. Refresh both when the controller version changes.
