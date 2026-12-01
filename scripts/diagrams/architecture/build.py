"""Builds docs/architecture-scenarios.html from scenes.py, stacks.py, layout.py, icons/ and engine.html.

Usage (from the repository root):
    python scripts/diagrams/architecture/build.py            write the page
    python scripts/diagrams/architecture/build.py --check    exit 1 when the committed page is not what the sources give
    python scripts/diagrams/architecture/build.py --out FILE write the page somewhere else

Before writing, the data is checked against the real templates: every resource of every template in
templates/stacks.json must have one row in stacks.py (and no row may name a resource that does not exist), the
imports drawn between stacks are read from the Fn::ImportValue names of the templates, and the scenes must be
consistent (nodes and edges of the scene, at most 14 visible nodes and 9 steps, known icons, no private data).
Needs PyYAML (scripts/requirements-dev.txt).
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from layout import NODE, SIZE, ZONES
from scenes import EDGES, NODES, SCENES
from stacks import OTHER, RESOURCES, STEPS, UNITS

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PAGE = REPO / "docs" / "architecture-scenarios.html"
AS_OF = "2026-11-30"
SOURCES = (
    "templates/*.yaml and stacks.json, chart/, chart-addons/, gitops/, scripts/argocd_*.sh, scripts/helm_addons.sh, "
    "scripts/buildspec.yml, scripts/cfn_deploy.py, .github/workflows/deploy*.yml, src/backend, docs/architecture.md, "
    "docs/technical.md"
)
LIMITS = {"nodes": 14, "steps": 9, "title": 18}
STACK_ROWS = (622, 742)  # below the VPC (node centres outside it) and inside the AWS zone
PRIVACY = (
    (r"(?<!\d)\d{12}(?!\d)", "12-digit number"),
    (r"[\w.+-]+@[\w-]+\.\w{2,}", "email"),
    (r"arn:aws[\w-]*:[\w-]*:[\w-]*:\d+", "ARN with an account"),
)
KINDS = {
    "call": "synchronous call",
    "event": "event or trust",
    "data": "data copy or metric",
    "control": "control plane or deployment",
    "alert": "alert or deny",
}
ICON_BY_TYPE = {
    "AWS::EC2::VPC": "vpc",
    "AWS::EC2::Subnet": "vpc",
    "AWS::EC2::InternetGateway": "igw",
    "AWS::EC2::VPCGatewayAttachment": "igw",
    "AWS::EC2::RouteTable": "vpc-router",
    "AWS::EC2::Route": "vpc-router",
    "AWS::EC2::SubnetRouteTableAssociation": "vpc-router",
    "AWS::EC2::VPCEndpoint": "vpc-endpoints",
    "AWS::EC2::EIP": "ec2-elastic-ip-address",
    "AWS::EC2::NatGateway": "nat",
    "AWS::EC2::SecurityGroup": "firewall-light",
    "AWS::EC2::SecurityGroupIngress": "firewall-light",
    "AWS::EC2::SecurityGroupEgress": "firewall-light",
    "AWS::EC2::FlowLog": "vpc-flow-logs",
    "AWS::EC2::LaunchTemplate": "ec2-instance",
    "AWS::EC2::Instance": "ec2-instance",
    "AWS::IAM::Role": "iam-role",
    "AWS::IAM::RolePolicy": "iam-role",
    "AWS::IAM::InstanceProfile": "iam-role",
    "AWS::KMS::Key": "kms",
    "AWS::KMS::Alias": "kms",
    "AWS::SNS::Topic": "sns-topic",
    "AWS::SNS::TopicPolicy": "sns-topic",
    "AWS::SNS::Subscription": "sns-email-notification",
    "AWS::Logs::LogGroup": "cw-logs",
    "AWS::CloudWatch::Alarm": "cw-alarm",
    "AWS::EKS::Cluster": "eks",
    "AWS::EKS::Addon": "eks",
    "AWS::EKS::Nodegroup": "eks",
    "AWS::EKS::Capability": "eks",
    "AWS::EKS::AccessEntry": "iam-permissions",
    "AWS::EKS::PodIdentityAssociation": "iam-temporary-security-credential",
    "AWS::RDS::DBInstance": "rds",
    "AWS::RDS::DBSubnetGroup": "rds",
    "AWS::RDS::DBParameterGroup": "rds",
    "AWS::RDS::DBProxy": "rds-proxy-instance",
    "AWS::RDS::DBProxyTargetGroup": "rds-proxy-instance",
    "AWS::SecretsManager::Secret": "secrets-manager",
    "AWS::SecretsManager::ResourcePolicy": "secrets-manager",
    "AWS::SecretsManager::RotationSchedule": "secrets-manager",
    "AWS::SQS::Queue": "sqs-queue",
    "AWS::SQS::QueuePolicy": "sqs-queue",
    "AWS::S3::Bucket": "s3-bucket",
    "AWS::S3::BucketPolicy": "s3-bucket",
    "AWS::ECR::Repository": "ecr",
    "AWS::CodeBuild::Project": "codebuild",
    "AWS::SSM::Parameter": "ssm-parameter-store",
    "AWS::SSM::Document": "ssm-documents",
    "AWS::Serverless::Function": "lambda-function",
    "AWS::Lambda::Permission": "lambda-function",
    "AWS::Scheduler::Schedule": "eventbridge-scheduler",
    "AWS::Events::Rule": "eventbridge-rule",
}
GROUP_BY_SERVICE = {
    "EC2": "EC2 and VPC",
    "IAM": "IAM",
    "KMS": "KMS",
    "SNS": "SNS",
    "Logs": "CloudWatch Logs",
    "CloudWatch": "CloudWatch alarms",
    "EKS": "EKS",
    "RDS": "RDS",
    "SecretsManager": "Secrets Manager",
    "SQS": "SQS",
    "S3": "S3",
    "ECR": "ECR",
    "CodeBuild": "CodeBuild",
    "SSM": "Systems Manager",
    "Serverless": "Lambda",
    "Lambda": "Lambda",
    "Scheduler": "EventBridge Scheduler",
    "Events": "EventBridge",
}
NAME_KEYS = (
    "Name",
    "RoleName",
    "QueueName",
    "BucketName",
    "AlarmName",
    "LogGroupName",
    "FunctionName",
    "TopicName",
    "AliasName",
    "DBInstanceIdentifier",
    "DBProxyName",
    "DBSubnetGroupName",
    "DBParameterGroupName",
    "GroupName",
    "InstanceProfileName",
)
IMPORT = re.compile(r"stk-\$\{RegionCode\}-\$\{Context\}-eks-([a-z]+)-\$\{EnvType\}:")


# ---------------------------------------------------------------- templates
class CfnLoader(yaml.SafeLoader):
    """Safe loader that keeps the CloudFormation short tags as {"Fn::X": value}."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    name = "Ref" if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
        if suffix == "GetAtt":
            value = str(value).split(".", 1)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]
    return {name: value}


CfnLoader.add_multi_constructor("!", _tag)


def read_templates(repo: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]]:
    """stacks.json entries (dev), parsed templates per unit, and the naming values of parameters/dev.json."""
    stacks = json.loads((repo / "templates" / "stacks.json").read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = stacks["environments"]["dev"]
    prod_units = [e["unit"] for e in stacks["environments"]["prod"]]
    if prod_units != [e["unit"] for e in entries]:
        raise SystemExit("FAIL stacks.json: dev and prod list different units; the page assumes one list")
    templates = {
        e["unit"]: yaml.load((repo / e["template"]).read_text(encoding="utf-8"), Loader=CfnLoader)  # noqa: S506 - safe
        for e in entries
    }
    params = json.loads((repo / "parameters" / "dev.json").read_text(encoding="utf-8"))["Parameters"]
    values = {"RegionCode": params["RegionCode"], "Context": params["Context"], "region": stacks["region"]}
    return entries, templates, values


def imports_of(template: Any) -> set[str]:
    found: set[str] = set()

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "Fn::ImportValue":
                    text = v.get("Fn::Sub") if isinstance(v, dict) else v
                    found.update(IMPORT.findall(text if isinstance(text, str) else json.dumps(text)))
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(template)
    return found


def resource_name(props: dict[str, Any], stack: str, values: dict[str, str]) -> str:
    """Deployed name with <env> and <account-id>, or "" when the template lets the service choose it."""
    raw: Any = None
    for key in NAME_KEYS:
        if key in props:
            raw = props[key]
            break
    if raw is None:
        tags = props.get("Tags")
        if isinstance(tags, list):
            raw = next((t.get("Value") for t in tags if isinstance(t, dict) and t.get("Key") == "Name"), None)
    if isinstance(raw, dict) and isinstance(raw.get("Fn::Sub"), str):
        raw = raw["Fn::Sub"]
    if not isinstance(raw, str):
        return ""
    subs = {
        "RegionCode": values["RegionCode"],
        "Context": values["Context"],
        "EnvType": "<env>",
        "AWS::AccountId": "<account-id>",
        "AWS::Region": values["region"],
        "AWS::Partition": "aws",
        "AWS::StackName": stack,
    }
    name = re.sub(r"\$\{([^}]+)\}", lambda m: subs.get(m.group(1), m.group(0)), raw)
    return "" if "${" in name else name


# ---------------------------------------------------------------- stacks scene and table
def build_stacks(
    entries: list[dict[str, Any]], templates: dict[str, dict[str, Any]], values: dict[str, str], err: list[str]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Nodes, edges and the scene of the Stacks tab, and the STACKS table."""
    units = [e["unit"] for e in entries]
    if set(units) != set(UNITS):
        err.append(f"stacks.py UNITS differ from stacks.json: {sorted(set(units) ^ set(UNITS))}")
        return {}, {}, {}, []
    nodes: dict[str, Any] = {}
    edges: dict[str, Any] = {}
    for e in entries:
        u = e["unit"]
        if UNITS[u]["pos"] is None:
            continue  # built but not deployed: listed in the table only, not drawn in the Stacks scene
        badge = "DEV ONLY" if e.get("onlyIf") else ""
        stack = e["stack"].removesuffix("-dev") + "-<env>"
        col, line = UNITS[u]["pos"]
        nodes[f"s_{u}"] = {
            "x": 368 + 170 * col,
            "y": STACK_ROWS[line],
            "w": 164,
            "pos": (col, line),
            "kind": "ops",
            "icon": "cfn-stack",
            "title": u,
            "sub": "SAM stack" if e["sam"] else "CFN stack",
            "detail": f"{stack}\n{UNITS[u]['desc']}\nTemplate: {e['template']}.",
            "scene": "stacks",
            **({"badge": badge, "bk": "info"} if badge else {}),
        }
    for nid, o in OTHER.items():
        nodes[nid] = {**o["slot"], "kind": "client", "icon": "cfn-stack", "scene": "stacks"}
        nodes[nid].update({k: o[k] for k in ("title", "sub", "detail")})

    deps = {u: sorted(imports_of(templates[u]) - {u}) for u in units}
    for u, ds in deps.items():
        late = [d for d in ds if units.index(d) > units.index(u)]
        if late:
            err.append(f"stack {u} imports from {late}, which are deployed after it")
    drawn = [u for u in units if UNITS[u]["pos"] is not None]
    incoming: dict[str, int] = {}
    for u in drawn:
        tn = nodes[f"s_{u}"]
        tcol, trow = tn["pos"]
        for k, d in enumerate(deps[u]):
            sn = nodes[f"s_{d}"]
            scol, srow = sn["pos"]
            n = len(deps[u])
            t_at = round((k + 1) / (n + 1), 3)
            f_at = round(min(0.85, max(0.15, 0.5 + 0.08 * (tcol - scol))), 3)
            ed: dict[str, Any] = {"from": f"s_{d}", "to": f"s_{u}", "kind": "event", "scene": "stacks", "state": "off"}
            sx, tx = sn["x"] + sn["w"] * f_at, tn["x"] + tn["w"] * t_at
            if srow == trow and abs(scol - tcol) == 1:
                left = scol < tcol
                ed.update(fromSide="r" if left else "l", toSide="l" if left else "r")
            elif srow == trow == 0:
                y = STACK_ROWS[0] - 10 - 8 * k
                ed.update(fromSide="t", toSide="t", fromAt=f_at, toAt=t_at, via=[[sx, y], [tx, y]])
            elif srow == trow == 1:
                y = STACK_ROWS[1] + 60 + 3 * k
                ed.update(fromSide="b", toSide="b", fromAt=f_at, toAt=t_at, via=[[sx, y], [tx, y]])
            elif srow < trow:
                y = STACK_ROWS[0] + 76 + 8 * k
                ed.update(fromSide="b", toSide="t", fromAt=f_at, toAt=t_at, via=[[sx, y], [tx, y]])
            else:
                err.append(f"stack edge {d} -> {u} goes upwards; reorder the slots in stacks.py")
            edges[f"s_{d}__{u}"] = ed
        incoming[u] = len(deps[u])

    steps: list[dict[str, Any]] = []
    lit: list[str] = []
    covered: list[str] = []
    for st in STEPS:
        group = drawn if st["units"] == "all" else st["units"]
        delta: dict[str, Any] = {"title": st["title"], "text": st["text"], "edges": dict.fromkeys(lit, "off")}
        mine = [f"s_{d}__{u}" for u in group for d in deps[u]] if st["units"] != "all" else []
        if mine:
            names = ", ".join(f"{u} reads {', '.join(deps[u])}" for u in group if deps[u])
            delta["text"] += f" Imports: {names}."
            delta["edges"].update(dict.fromkeys(mine, "on"))
            delta["flow"] = [mine]
        delta["pulse"] = [f"s_{u}" for u in group] + (list(OTHER) if st["units"] == "all" else [])
        steps.append(delta)
        lit = mine
        covered += [u for u in group if st["units"] != "all"]
    if sorted(covered) != sorted(drawn) or covered != [u for u in drawn if u in covered]:
        err.append(f"stacks.py STEPS must walk every unit once, in deploy order: {covered}")
    scene = {
        "id": "stacks",
        "tab": "10. Stacks",
        "desc": (
            "What is deployed: one CloudFormation (or SAM) stack per unit of templates/stacks.json, in deploy order. "
            "The dashed lines are the exports each stack imports; the table below lists every resource."
        ),
        "steps": steps,
        "late": [],
        "startDelta": {},
    }

    table: list[dict[str, Any]] = []
    for e in entries:
        u = e["unit"]
        res: dict[str, Any] = templates[u].get("Resources", {})
        described = RESOURCES.get(u, {})
        missing, extra = sorted(set(res) - set(described)), sorted(set(described) - set(res))
        if missing:
            err.append(f"stacks.py RESOURCES[{u}] lacks {missing}: describe every resource of {e['template']}")
        if extra:
            err.append(f"stacks.py RESOURCES[{u}] names resources that are not in {e['template']}: {extra}")
        stack = e["stack"].removesuffix("-dev") + "-<env>"
        rows: list[dict[str, Any]] = []
        for logical, body in res.items():
            if logical not in described:
                continue
            rtype = body["Type"]
            desc, where = described[logical]
            icon = ICON_BY_TYPE.get(rtype)
            if not icon:
                err.append(f"{u}.{logical}: no icon for type {rtype}; add it to ICON_BY_TYPE")
                continue
            row: dict[str, Any] = {
                "group": GROUP_BY_SERVICE.get(rtype.split("::")[1], rtype.split("::")[1]),
                "icon": icon,
                "logical": logical,
                "type": rtype,
                "desc": desc,
            }
            name = resource_name(body.get("Properties", {}) or {}, stack, values)
            if name:
                row["name"] = name
            if where.startswith("zone:"):
                row["zone"] = where.split(":", 1)[1]
            elif where:
                row["node"] = where
            rows.append(row)
        order = list(dict.fromkeys(r["group"] for r in rows))
        rows.sort(key=lambda r: order.index(r["group"]))
        tool = ("SAM" if e["sam"] else "CFN") + (", DEV ONLY" if e.get("onlyIf") else "")
        tool += f", {UNITS[u]['tool']}" if UNITS[u].get("tool") else ""
        table.append(
            {
                "id": f"stk-{u}",
                "title": u,
                "tool": tool,
                "icon": "cfn-stack",
                "name": stack,
                "desc": UNITS[u]["desc"],
                "scene": "stacks",
                "resources": rows,
            }
            | ({"node": f"s_{u}"} if UNITS[u]["pos"] is not None else {})
        )
    return nodes, edges, scene, table


# ---------------------------------------------------------------- scenes
def check_and_states(
    nodes: dict[str, Any],
    edges: dict[str, Any],
    scenes: list[dict[str, Any]],
    table: list[dict[str, Any]],
    err: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validates the scenes and returns STATES and the SCENES of the page (without build-only keys)."""
    zones = {z["id"] for z in ZONES}
    for nid, n in nodes.items():
        w = n.get("w", NODE[0])
        room = w - (58 if n.get("icon") else 20)
        if len(n["title"]) > LIMITS["title"] or len(n["title"]) * 7.8 > room:
            err.append(f"node {nid}: title '{n['title']}' does not fit a {w} wide box; shorten it or widen the box")
        for line in str(n.get("sub", "")).split("\n"):
            if len(line) * 6.6 > room:
                err.append(f"node {nid}: sub '{line}' does not fit a {w} wide box")
        if n.get("zone") and n["zone"] not in zones:
            err.append(f"node {nid}: unknown zone {n['zone']}")
        if not n.get("detail"):
            err.append(f"node {nid}: detail missing")
    for eid, e in edges.items():
        for end in ("from", "to"):
            if e[end] not in nodes:
                err.append(f"edge {eid}: {end} {e[end]} is not a node")
            elif nodes[e[end]]["scene"] != e["scene"]:
                err.append(f"edge {eid}: {end} {e[end]} belongs to another scene")
        if e["kind"] not in KINDS:
            err.append(f"edge {eid}: unknown kind {e['kind']}")
    states: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    ids = [s["id"] for s in scenes]
    if len(set(ids)) != len(ids):
        err.append(f"duplicate scene ids: {ids}")
    for sc in scenes:
        sid = sc["id"]
        mine_n = {k for k, n in nodes.items() if n["scene"] == sid}
        mine_e = {k for k, e in edges.items() if e["scene"] == sid}
        if len(sc["steps"]) > LIMITS["steps"]:
            err.append(f"scene {sid}: {len(sc['steps'])} steps (limit {LIMITS['steps']})")
        if len(mine_n) > LIMITS["nodes"]:
            err.append(f"scene {sid}: {len(mine_n)} nodes (limit {LIMITS['nodes']})")
        start: dict[str, Any] = {
            "nodes": {k: {"mode": "hidden"} for k in nodes if k not in mine_n},
            "edges": {k: "off" for k in edges if k not in mine_e or k in sc["late"]},
            "labels": {},
        }
        for k, v in sc["startDelta"].get("nodes", {}).items():
            start["nodes"][k] = {**start["nodes"].get(k, {}), **v}
        start["edges"].update(sc["startDelta"].get("edges", {}))
        states[sid] = start
        used: set[str] = set()
        for i, st in enumerate(sc["steps"]):
            tag = f"scene {sid} step {i + 1}"
            refs_n = set(st.get("nodes", {})) | set(st.get("pulse", [])) | set(st.get("alarm", []))
            refs_e = set(st.get("edges", {})) | set(st.get("labels", {}))
            for item in st.get("flow", []):
                for raw in item if isinstance(item, list) else [item]:
                    refs_e.add(raw.lstrip("~!"))
            for k in refs_n - mine_n:
                err.append(f"{tag}: node {k} is not a node of this scene")
            for k in refs_e - mine_e:
                err.append(f"{tag}: edge {k} is not an edge of this scene")
            used |= refs_e
            if not st.get("title") or not st.get("text"):
                err.append(f"{tag}: title and text are required")
        for k in sorted(mine_e - used):
            err.append(f"scene {sid}: edge {k} is never used by a step")
        out.append({k: v for k, v in sc.items() if k not in ("late", "startDelta")} | {"start": sid})
    first_scene: dict[str, str] = {}
    for sc in scenes:
        for k, n in nodes.items():
            if n["scene"] == sc["id"]:
                first_scene.setdefault(k, sc["id"])
    for st in table:
        for r in st["resources"]:
            if r.get("node"):
                if r["node"] not in nodes:
                    err.append(f"table {st['id']}.{r['logical']}: node {r['node']} does not exist")
                else:
                    r["scene"] = first_scene[r["node"]]
            elif r.get("zone") and r["zone"] not in zones:
                err.append(f"table {st['id']}.{r['logical']}: zone {r['zone']} does not exist")
    return states, out


# ---------------------------------------------------------------- output
def js(value: Any) -> str:
    """JavaScript literal: identifier keys unquoted (so the checker sees `icon:"key"`), JSON values."""
    if isinstance(value, dict):
        parts = []
        for k, v in value.items():
            key = k if re.fullmatch(r"[A-Za-z_$][\w$]*", k) else json.dumps(k)
            parts.append(f"{key}:{js(v)}")
        return "{" + ", ".join(parts) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(js(v) for v in value) + "]"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return json.dumps(value, ensure_ascii=False)


def block(name: str, value: dict[str, Any] | list[Any]) -> str:
    items = value.items() if isinstance(value, dict) else enumerate(value)
    lines = []
    for k, v in items:
        lines.append(f"  {js(v)}," if isinstance(value, list) else f"  {js({k: v})[1:-1]},")
    o, c = ("[", "]") if isinstance(value, list) else ("{", "}")
    return f"const {name} = {o}\n" + "\n".join(lines) + f"\n{c};\n"


def render(repo: Path) -> tuple[bytes, list[str], str]:
    err: list[str] = []
    entries, templates, values = read_templates(repo)
    s_nodes, s_edges, s_scene, table = build_stacks(entries, templates, values, err)
    strip = ("scene", "pos")
    nodes = {**NODES, **s_nodes}
    edges = {**EDGES, **s_edges}
    scenes = [*SCENES, s_scene] if s_scene else list(SCENES)
    states, page_scenes = check_and_states(nodes, edges, scenes, table, err)

    used_icons = {n["icon"] for n in nodes.values()} | {z["icon"] for z in ZONES if z.get("icon")}
    used_icons |= {st["icon"] for st in table} | {r["icon"] for st in table for r in st["resources"]}
    icons: dict[str, str] = {}
    for key in sorted(used_icons):
        f = HERE / "icons" / f"{key}.svg"
        if not f.is_file():
            err.append(f"icon {key}: {f.relative_to(repo)} missing (copy it from the official pack, see README)")
            continue
        icons[key] = "data:image/svg+xml;base64," + base64.b64encode(f.read_bytes()).decode("ascii")
    extra = sorted(p.stem for p in (HERE / "icons").glob("*.svg") if p.stem not in used_icons)
    if extra:
        err.append(f"icons not used by the page (remove them): {extra}")

    meta = {
        "title": "Calculator, EKS version: scenarios and governance",
        "subtitle": (
            "How a request, a CSV file and a release travel through what is built today, and through which layers "
            "anyone (pipeline, owner, pod) can change the cluster. Kubernetes objects, Helm and GitHub have no "
            "official AWS icon: generic AWS icons are used and named in each box."
        ),
        "asOf": AS_OF,
        "source": SOURCES,
        "envs": ["dev", "prod"],
        "size": SIZE,
        "node": NODE,
    }
    data = "".join(
        [
            block("META", meta),
            block("ICONS", icons),
            block("KINDS", {k: v for k, v in KINDS.items() if any(e["kind"] == k for e in edges.values())}),
            block("ZONES", ZONES),
            block("NODES", {k: {a: b for a, b in v.items() if a not in strip} for k, v in nodes.items()}),
            block("EDGES", {k: {a: b for a, b in v.items() if a not in strip} for k, v in edges.items()}),
            block("STATES", states),
            block("SCENES", page_scenes),
            block("STACKS", table),
        ]
    )
    text_only = data.split("const ICONS", 1)[0] + data.split("const KINDS", 1)[1]
    for pattern, what in PRIVACY:
        found = re.search(pattern, text_only)
        if found:
            err.append(f"privacy: {what} found: {found.group()}")

    engine = (HERE / "engine.html").read_text(encoding="utf-8")
    start = engine.index("\nconst META = {") + 1
    end = engine.index("/* =====", engine.index("// STACKS (optional)"))
    head = engine[:start].replace("<title>Scenario animation</title>", f"<title>{meta['title']}</title>")
    note = "// Generated by scripts/diagrams/architecture/build.py from scenes.py, stacks.py and the templates.\n"
    html = head + note + data + "\n" + engine[end:]
    summary = (
        f"scenes={len(page_scenes)} steps={sum(len(s['steps']) for s in page_scenes)} nodes={len(nodes)} "
        f"edges={len(edges)} stacks={len(table)} resources={sum(len(s['resources']) for s in table)} icons={len(icons)}"
    )
    return html.replace("\r\n", "\n").encode("utf-8"), err, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, default=PAGE, help="where to write the page (default: %(default)s)")
    parser.add_argument("--check", action="store_true", help="compare with the committed page instead of writing")
    args = parser.parse_args(argv)
    page, err, summary = render(REPO)
    if err:
        print("\n".join("FAIL " + e for e in err))
        return 1
    if args.check:
        if PAGE.is_file() and PAGE.read_bytes() == page:
            print(f"OK {PAGE.relative_to(REPO)} is up to date ({summary})")
            return 0
        print(f"FAIL {PAGE.relative_to(REPO)} is stale: run python scripts/diagrams/architecture/build.py")
        return 1
    args.out.write_bytes(page)
    print(f"OK {args.out} {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
