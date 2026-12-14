# Architecture scenarios page generator

Sources of `docs/architecture-scenarios.html`, the offline page that animates what is built today: the API request,
the rejected requests, the CSV ingestion, a release with its migration, the release failure fixed in commit 9e22e2f,
how the EKS cluster is governed (layers, then one tab per actor: pipeline, owner through the bastion, a pod) and the
stacks with a table of every resource of the templates.

| File | What it holds |
|---|---|
| `layout.py` | Canvas size, the shared zones (other repositories, AWS account, VPC, EKS cluster, namespace) and the slots where nodes may sit. |
| `scenes.py` | Nodes, edges and steps of scenes 1 to 9. Each node and edge belongs to one scene; the build hides the others. |
| `stacks.py` | Stacks scene (placement, step texts) and the purpose of every resource of every template, with the node that shows it. |
| `icons/` | Official AWS Architecture Icons (release 07312025), copied byte for byte from the icon registry; file name = registry key. Never edit, recolour or crop them. |
| `engine.html` | The scenario animation engine (layout, playback, themes, resource table). Vendored as is; the data is injected. |
| `build.py` | Checks the data against `templates/stacks.json` and the templates, and writes the page. |

## Regenerate

From the repository root, with the tools of `scripts/requirements-dev.txt` installed (PyYAML is the only dependency):

```bash
python scripts/diagrams/architecture/build.py          # writes docs/architecture-scenarios.html
python scripts/diagrams/architecture/build.py --check  # exit 1 if the committed page differs from what the sources give
```

The output is deterministic. The build fails (and writes nothing) when a template resource has no row in `stacks.py`
(or a row names a resource that no longer exists), when a stack imports from a stack deployed after it, when a step
names a node or edge of another scene, when a scene passes 14 nodes or 9 steps, when a box text does not fit, when an
icon file is missing or unused, or when the data holds a 12-digit number, an e-mail address or an ARN with an account.
The imports drawn in the Stacks scene are read from the `Fn::ImportValue` names of the templates.
`scripts/tests/test_architecture_page.py` runs `--check` in CI.

## When to update

- A resource added, removed or renamed in `templates/`: the build fails until `stacks.py` describes it.
- A change in `chart/`, `chart-addons/`, `scripts/helm_*.sh`, `scripts/buildspec.yml`, the deploy workflows or the
  access model (access entries, Pod Identity, NetworkPolicies): read the changed code and update the captions in
  `scenes.py`. The build cannot check prose.
- Set `AS_OF` in `build.py` to the date of the change, run the build, open the page in a browser, look at the changed
  scenes (light and dark), then commit the sources and the page together.

## Rules for the data

- Draw only what the code says. A claim that is only in documentation, or only in another repository, stays out or is
  marked as such (the GitHub deployment role is "not in this repo").
- Plain English; at most two or three sentences per step; one idea per step.
- No account ids, e-mail addresses, ARNs with account numbers, IP addresses or secret values: use `<env>`,
  `<account-id>` and `<run id>` placeholders.
- New icon: `python <diagram-standards skill>/scripts/icons.py path <key> --cloud aws`, copy that file to
  `icons/<key>.svg`. Kubernetes objects, Helm and GitHub have no official AWS icon: use a generic AWS icon and say so
  in the node detail.
