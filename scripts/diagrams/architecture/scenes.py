# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Scenes of the architecture page: nodes, edges and the steps of each scenario, drawn from what is built.

Each node and edge belongs to one scene (its id starts with the scene prefix). build.py hides everything else at
the start of a scene, so every scene can place its own nodes in the shared zones of layout.py.
Every claim in a caption must be traceable to templates/, chart/, chart-addons/, scripts/ or src/; the README lists
the sources and what was left out.
"""

from typing import Any

from layout import EL, ET, NS, OTH, OUT, A, B, D, R

NODES: dict[str, dict[str, Any]] = {}
EDGES: dict[str, dict[str, Any]] = {}
SCENES: list[dict[str, Any]] = []
_scene = ""


def begin(scene_id: str) -> None:
    global _scene
    _scene = scene_id


def node(nid: str, slot: dict[str, int], kind: str, icon: str, title: str, sub: str, detail: str, **kw: Any) -> None:
    if nid in NODES:
        raise ValueError(f"duplicate node {nid}")
    NODES[nid] = {
        **slot,
        "kind": kind,
        "icon": icon,
        "title": title,
        "sub": sub,
        "detail": detail,
        "scene": _scene,
        **kw,
    }


def edge(eid: str, a: str, b: str, kind: str, label: str = "", **kw: Any) -> None:
    if eid in EDGES:
        raise ValueError(f"duplicate edge {eid}")
    e: dict[str, Any] = {"from": a, "to": b, "kind": kind, "scene": _scene, **kw}
    if label:
        e["label"] = label
    EDGES[eid] = e


def scene(
    tab: str, desc: str, steps: list[dict[str, Any]], late: tuple[str, ...] = (), start: dict[str, Any] | None = None
) -> None:
    SCENES.append(
        {"id": _scene, "tab": tab, "desc": desc, "steps": steps, "late": list(late), "startDelta": start or {}}
    )


def step(title: str, text: str, **kw: Any) -> dict[str, Any]:
    return {"title": title, "text": text, **kw}


OPS = ("add", "sub", "mul", "div", "hist")

# =====================================================================================================
# 1. API request
# =====================================================================================================
begin("request")
node(
    "r_browser",
    OUT(394),
    "client",
    "client-light",
    "Browser",
    "with ID token",
    "The web page of the webpage repository, running in the browser. It sends the Cognito ID token of the signed-in user in the Authorization header.",
)
node(
    "r_r53",
    OTH(250),
    "edge",
    "route-53",
    "Route 53",
    "weighted DNS",
    "Owned by the shared-resources repository. One weighted alias record per registered backend; this backend is registered as eks through the SSM parameters /oecalc/<env>/api-backends/eks/dns-name and hosted-zone-id.",
)
node(
    "r_cog",
    OTH(538),
    "auth",
    "cognito",
    "Cognito pool",
    "token keys",
    "User pool of the webpage repository. The load balancer downloads its public keys (JWKS) over 443 to verify the ID tokens; the pool id and app client id reach this repository as GitHub variables.",
)
node(
    "r_alb",
    A(394),
    "edge",
    "alb",
    "Load balancer",
    "ALB, HTTPS 443",
    "Internet-facing Application Load Balancer created by the AWS Load Balancer Controller from two Ingress objects of one group. TLS policy ELBSecurityPolicy-TLS13-1-2-2021-06, HTTP redirected to HTTPS, exact path rules, listener default fixed 404, IP targets. WAF ACL in prod only.",
)
for i, op in enumerate(OPS):
    name = "history" if op == "hist" else op
    node(
        f"r_{op}",
        NS(i),
        "compute",
        "generic-application-light",
        f"{name} pods",
        f"Deployment {name}",
        f"Deployment, Service and HorizontalPodAutoscaler {name} (chart/templates/workloads.yaml, hpa.yaml). Same image as every workload, started with the argument {name}; service account {'history' if op == 'hist' else 'calc'}. No official icon for a Kubernetes pod: generic application icon.",
    )
node(
    "r_sec",
    R(250),
    "data",
    "secrets-manager",
    "Secrets Manager",
    "application secret",
    "Secret sm-useast2-oecalc-eks-app-<env> of the limited database user calc_app (rotated every 3 days). The calc role (add, sub, mul, div) and the history role may read it.",
)
node(
    "r_proxy",
    D(394),
    "data",
    "rds-proxy-instance",
    "RDS Proxy",
    "TLS required",
    "rdsp-useast2-oecalc-eks-<env>: pools the connections of the application user, TLS required, no IAM database authentication. The pods verify its certificate (verify-full).",
)
node(
    "r_db",
    D(538),
    "data",
    "rds",
    "PostgreSQL 17",
    "RDS instance",
    "rds-useast2-oecalc-eks-<env>, db.t4g.micro, encrypted with the data key, rds.force_ssl=1. Single-AZ in dev, Multi-AZ with deletion protection in prod.",
)
edge("r_br_r53", "r_browser", "r_r53", "call", "DNS", fromSide="t", toSide="l", labelAt=0.3)
edge("r_br_alb", "r_browser", "r_alb", "call", "HTTPS 443", fromSide="r", toSide="l", labelAt=0.3)
edge("r_alb_cog", "r_alb", "r_cog", "call", "JWKS", fromSide="b", toSide="r", labelAt=0.4)
for i, op in enumerate(OPS):
    # Outer targets turn first, so the five lines never cross (alb y 394, pods y 250 + 72 i, proxy y 394).
    ya, xa, xp = 394 + 56 * (0.2 + 0.15 * i), (600, 628, 0, 628, 600)[i], (972, 963, 0, 963, 972)[i]
    edge(
        f"r_alb_{op}",
        "r_alb",
        f"r_{op}",
        "call",
        "path rule" if op == "add" else "",
        fromSide="r",
        toSide="l",
        fromAt=0.2 + 0.15 * i,
        labelAt=0.8,
        **({"via": [[xa, ya], [xa, 278 + 72 * i]]} if xa else {}),
    )
    edge(
        f"r_{op}_px",
        f"r_{op}",
        "r_proxy",
        "call",
        "",
        fromSide="r",
        toSide="l",
        toAt=0.2 + 0.15 * i,
        **({"via": [[xp, 278 + 72 * i], [xp, ya]]} if xp else {}),
    )
edge("r_add_sec", "r_add", "r_sec", "call", "read secret", fromSide="r", toSide="l")
edge("r_px_db", "r_proxy", "r_db", "call", "5432, TLS", fromSide="b", toSide="t")
scene(
    "1. API request",
    "A calculation from the browser to the database and back. Route 53 and Cognito belong to other repositories; everything else is built here.",
    [
        step(
            "The browser looks up the API name",
            "The web page calls the API host name of its environment. Route 53, owned by shared-resources, answers with the load balancer of the backend that has weight; this backend is registered there as eks.",
            flow=["r_br_r53", "~r_br_r53"],
        ),
        step(
            "HTTPS to the load balancer",
            "The request reaches the internet-facing load balancer on port 443 (TLS 1.3, TLS 1.2 fallback) with the ID token in the Authorization header. Plain HTTP on port 80 is only redirected to HTTPS.",
            flow=["r_br_alb"],
        ),
        step(
            "The load balancer checks the token",
            "The rules of the calculator-api Ingress validate the JWT against the pool keys: signature, issuer, expiry, aud equal to the app client id of the environment and token_use equal to id. The pods never verify tokens themselves.",
            flow=["r_alb_cog", "~r_alb_cog"],
            pulse=["r_alb"],
        ),
        step(
            "The exact path picks the operation",
            "POST /api/v1/add (or /api/eks/v1/add) matches an exact path rule and goes to a target group of the add service, straight to a pod address on port 8443. The pod's network policy admits only the load balancer subnets.",
            flow=["r_alb_add"],
        ),
        step(
            "The pod reads the database password",
            "The add pod runs as service account calc. EKS Pod Identity gives it the calc role, which may read the application secret and nothing else from Secrets Manager.",
            flow=["r_add_sec", "~r_add_sec"],
        ),
        step(
            "The calculation is saved",
            "The pod connects to RDS Proxy as the limited user calc_app over verified TLS; the proxy pools connections to PostgreSQL. The row is saved before the answer is sent.",
            flow=["r_add_px", "r_px_db"],
        ),
        step(
            "The answer goes back",
            "200 with the result and backend eks travels back the same way. If the database does not answer within 3 seconds the pod returns 500 and publishes a throttled alert.",
            flow=["~r_px_db", "~r_add_px", "~r_alb_add", "~r_br_alb"],
        ),
        step(
            "sub, mul and div work the same way",
            "Each operation has its own Deployment, Service and target groups, but all run the same image with a different argument and share the calc identity. Each scales on CPU between 1 and 4 pods in dev (2 to 4 in prod).",
            flow=[["r_alb_sub", "r_alb_mul", "r_alb_div"], ["r_sub_px", "r_mul_px", "r_div_px"]],
        ),
        step(
            "history reads the saved calculations",
            "GET /api/v1/history returns the latest calculations through the same proxy. Its own identity, history, can also read the key that signs the paging cursors; no other pod can.",
            flow=["r_alb_hist", "r_hist_px", "r_px_db", "~r_px_db", "~r_hist_px", "~r_alb_hist"],
        ),
    ],
)

# =====================================================================================================
# 2. Rejected requests
# =====================================================================================================
begin("rejected")
node(
    "j_browser",
    OUT(394),
    "client",
    "client-light",
    "Browser",
    "web page",
    "The web page in the browser (or any HTTP client).",
)
node(
    "j_cog",
    OTH(538),
    "auth",
    "cognito",
    "Cognito pool",
    "token keys",
    "User pool of the webpage repository; its public keys (JWKS) verify the ID tokens.",
)
node(
    "j_alb",
    A(394),
    "edge",
    "alb",
    "Load balancer",
    "ALB, HTTPS 443",
    "Two Ingress objects in one group: calculator-preflight (order 10, OPTIONS only, no authentication) and calculator-api (order 20, jwt-validation). Listener default: fixed 404.",
)
node(
    "j_add",
    NS(0),
    "compute",
    "generic-application-light",
    "add pods",
    "Deployment add",
    "API pod. Its NetworkPolicy add-network admits only the load balancer subnets on port 8443.",
)
node(
    "j_ing",
    NS(3),
    "compute",
    "generic-application-light",
    "ingest pod",
    "another pod",
    "The ingestion worker, used here as an example of any other pod in the cluster. It has no ingress and is not allowed to call the API pods.",
)
edge("j_br_alb", "j_browser", "j_alb", "call", "HTTPS 443", fromSide="r", toSide="l", labelAt=0.3)
edge("j_alb_cog", "j_alb", "j_cog", "call", "JWKS", fromSide="b", toSide="r", labelAt=0.4)
edge("j_alb_add", "j_alb", "j_add", "call", "", fromSide="r", toSide="l", labelAt=0.75)
edge("j_ing_add", "j_ing", "j_add", "call", "direct call", fromSide="t", toSide="b", fromAt=0.5, toAt=0.5, labelAt=0.5)
scene(
    "2. Rejected requests",
    "What is refused, and where. Only the preflight and requests with a valid ID token ever reach a pod.",
    [
        step(
            "The CORS preflight needs no token",
            "The browser first sends OPTIONS. The calculator-preflight Ingress (order 10, evaluated first) matches OPTIONS only and has no authentication, so the pod answers 204 with the allowed origin of the environment.",
            labels={"j_alb_add": "OPTIONS"},
            flow=["j_br_alb", "j_alb_add", "~j_alb_add", "~j_br_alb"],
        ),
        step(
            "No token: 401 from the load balancer",
            "A POST without a token matches the calculator-api rules (order 20), which require a valid ID token. The load balancer answers 401 itself: the request never reaches a pod and the body is not the JSON error shape of the API.",
            nodes={"j_alb": {"badge": "401", "bk": "bad"}},
            labels={"j_alb_add": "POST"},
            flow=["j_br_alb", "!j_alb_add"],
        ),
        step(
            "A wrong token is also 401",
            "An expired token, an access token instead of the ID token, or a token for another app client fails the check of signature and claims. Same 401, same place.",
            flow=["j_br_alb", "j_alb_cog", "~j_alb_cog", "!j_alb_add"],
        ),
        step(
            "A path without a rule gets 404",
            "Paths match exactly. Any other path, /health included, has no rule, so the listener's fixed 404 answers; /health is only for the target group health checks and the Kubernetes probes.",
            nodes={"j_alb": {"badge": "404", "bk": "warn"}},
            flow=["j_br_alb", "~j_br_alb"],
        ),
        step(
            "Another pod cannot skip the check",
            "The API pods accept traffic only from the two public subnets of the load balancer, on port 8443. A direct call from any other pod is dropped by the network policy, so nothing inside the cluster can bypass the token validation.",
            nodes={"j_alb": {"badge": ""}},
            flow=["!j_ing_add"],
        ),
        step(
            "Valid token, invalid body: 400",
            "With a valid token the request reaches the pod, which validates the body and answers 400 VALIDATION_ERROR (or DIVISION_BY_ZERO). Invalid requests never send an alert.",
            nodes={"j_add": {"badge": "400", "bk": "warn"}},
            labels={"j_alb_add": "POST"},
            flow=["j_br_alb", "j_alb_add", "~j_alb_add", "~j_br_alb"],
        ),
    ],
)

# =====================================================================================================
# 3. CSV ingestion
# =====================================================================================================
begin("ingest")
node(
    "i_owner",
    OUT(58),
    "client",
    "user-light",
    "Owner",
    "uploads a .csv",
    "The owner of the project. Drops CSV files in the ingestion bucket and receives the alert emails (the subscription must be confirmed once).",
)
node(
    "i_inc",
    R(58),
    "data",
    "s3-bucket",
    "incoming/",
    "ingestion bucket",
    "Prefix incoming/ of bckt-useast2-oecalc-eks-ingest-<account-id>-<env>: encrypted with the data key, versioned, TLS only, Block Public Access. Kept 30 days.",
)
node(
    "i_proc",
    R(130),
    "data",
    "s3-bucket",
    "processed/",
    "ingestion bucket",
    "Files fully handled by the worker. Kept 30 days in dev, 90 in prod.",
)
node(
    "i_rej",
    R(202),
    "data",
    "s3-bucket",
    "rejected/",
    "ingestion bucket",
    "Files that are not UTF-8 CSV, have a wrong header or are larger than 5 MB.",
)
node(
    "i_rep",
    R(274),
    "data",
    "s3-bucket",
    "reports/",
    "ingestion bucket",
    "<name>.csv.txt: invalid rows with line and reason (at most 1000 listed). Kept 30 days in dev, 365 in prod.",
)
node(
    "i_sqs",
    R(346),
    "data",
    "sqs-queue",
    "Ingest queue",
    "visibility 300 s",
    "sqs-useast2-oecalc-eks-ingest-<env>: long polling, visibility timeout 300 s, encrypted, TLS only; its policy accepts events from the ingestion bucket only.",
)
node(
    "i_dlq",
    R(418),
    "data",
    "sqs-queue",
    "Ingest DLQ",
    "after 3 receives",
    "sqs-useast2-oecalc-eks-ingest-dlq-<env>: receives a message after 3 failed receives (MaxReceiveCount 3).",
)
node(
    "i_alarm",
    R(490),
    "ops",
    "cw-alarm",
    "Alarm ingest-dlq",
    "messages > 0",
    "alm-useast2-oecalc-eks-ingest-dlq-<env> (alarms stack): any visible message in the dead-letter queue. A second alarm, ingest-queue-age, watches the oldest message of the main queue.",
)
node(
    "i_sns",
    R(562),
    "ops",
    "sns-topic",
    "Alerts topic",
    "email",
    "sns-useast2-oecalc-eks-alerts-<env> (security stack): email subscription to the owner, encrypted with the data key, TLS only.",
)
node(
    "i_ing",
    NS(2),
    "compute",
    "generic-application-light",
    "ingest pod",
    "Deployment ingest",
    "The ingestion worker: one replica, no Service, no ingress, service account ingest. Its pod identity (role ingest, storage stack) may receive from the queue, read and move files of the four prefixes, read the application secret and publish alerts.",
)
node(
    "i_proxy",
    A(394),
    "data",
    "rds-proxy-instance",
    "RDS Proxy",
    "TLS required",
    "Same proxy as the API pods use; the worker connects as calc_app.",
)
node(
    "i_db",
    A(538),
    "data",
    "rds",
    "PostgreSQL 17",
    "RDS instance",
    "Table calculations; a row id derived from the content makes a second ingestion of the same file a no-op.",
)
edge("i_owner_inc", "i_owner", "i_inc", "call", "upload .csv", fromSide="r", toSide="l", toAt=0.3, labelAt=0.12)
edge("i_inc_sqs", "i_inc", "i_sqs", "event", "", fromSide="r", toSide="r")
edge("i_ing_sqs", "i_ing", "i_sqs", "call", "long poll", fromSide="r", toSide="l", fromAt=0.1, labelAt=0.85)
edge("i_ing_inc", "i_ing", "i_inc", "call", "read file", fromSide="r", toSide="l", fromAt=0.25, toAt=0.7, labelAt=0.9)
edge("i_ing_proc", "i_ing", "i_proc", "call", "move", fromSide="r", toSide="l", fromAt=0.4, labelAt=0.9)
edge("i_ing_rep", "i_ing", "i_rep", "call", "report", fromSide="r", toSide="l", fromAt=0.55, labelAt=0.85)
edge("i_ing_rej", "i_ing", "i_rej", "call", "move", fromSide="r", toSide="l", fromAt=0.7, labelAt=0.88)
edge("i_ing_sns", "i_ing", "i_sns", "alert", "alert", fromSide="r", toSide="l", fromAt=0.9, labelAt=0.85)
edge("i_ing_px", "i_ing", "i_proxy", "call", "rows, batches of 500", fromSide="l", toSide="r", labelAt=0.5)
edge("i_px_db", "i_proxy", "i_db", "call", "5432", fromSide="b", toSide="t")
edge("i_sqs_dlq", "i_sqs", "i_dlq", "event", "", fromSide="b", toSide="t")
edge("i_dlq_alarm", "i_dlq", "i_alarm", "data", "", fromSide="b", toSide="t")
edge("i_alarm_sns", "i_alarm", "i_sns", "alert", "", fromSide="b", toSide="t")
edge(
    "i_sns_owner",
    "i_sns",
    "i_owner",
    "alert",
    "email",
    fromSide="b",
    toSide="b",
    via=[[1257, 800], [95, 800]],
    labelAt=0.45,
)
scene(
    "3. CSV ingestion",
    "A CSV file dropped in the bucket becomes rows in the database, with reports, rejections and the dead-letter path when something fails.",
    [
        step(
            "The owner drops a CSV file",
            "A .csv file is uploaded under incoming/ of the ingestion bucket. The bucket is encrypted with the data key, versioned and accepts TLS only.",
            flow=["i_owner_inc"],
        ),
        step(
            "S3 puts an event on the queue",
            "Only objects created under incoming/ with the suffix .csv send an event, and the queue policy accepts events from this bucket only.",
            flow=["i_inc_sqs"],
        ),
        step(
            "The worker long-polls the queue",
            "The ingestion worker (one pod, no ingress) waits up to 20 seconds per receive and takes one message. The message stays hidden for 300 seconds while the file is handled.",
            flow=["i_ing_sqs", "~i_ing_sqs"],
        ),
        step(
            "It reads the file",
            "Only keys of the form incoming/<name>.csv are accepted (no path tricks) and the file must be 5 MB or less. The worker reads it with its own pod identity, the ingest role.",
            flow=["i_ing_inc", "~i_ing_inc"],
        ),
        step(
            "Valid rows are saved in batches",
            "Rows go through RDS Proxy in batches of 500, one transaction each, with ON CONFLICT DO NOTHING. Ingesting the same file twice creates no duplicates.",
            flow=["i_ing_px", "i_px_db"],
        ),
        step(
            "The file is filed and the message deleted",
            "The file moves to processed/ and the invalid rows, if any, are listed in reports/<name>.csv.txt. Only then is the message deleted from the queue.",
            flow=[["i_ing_proc", "i_ing_rep"]],
        ),
        step(
            "A bad file is rejected, with an email",
            "A file that is not UTF-8 CSV, has a wrong header or is larger than 5 MB moves to rejected/ with a report, and the worker publishes an alert to the topic, which emails the owner.",
            flow=["i_ing_rej", "i_ing_sns", "i_sns_owner"],
        ),
        step(
            "An infrastructure failure: retry, then DLQ",
            "If the database or S3 fails, the message is not deleted and becomes visible again after 300 seconds. After 3 receives SQS moves it to the dead-letter queue; the file stays in incoming/.",
            nodes={"i_proxy": {"mode": "down", "badge": "DOWN", "bk": "bad"}},
            flow=["!i_ing_px", "i_sqs_dlq"],
        ),
        step(
            "The alarm emails the owner",
            "Alarm ingest-dlq fires as soon as the dead-letter queue holds a message, and the alerts topic emails the owner, who decides what to do with the file. A second alarm watches how old the oldest message of the main queue is.",
            nodes={"i_proxy": {"mode": "normal", "badge": ""}, "i_alarm": {"badge": "ALARM", "bk": "bad"}},
            flow=["i_dlq_alarm", "i_alarm_sns", "i_sns_owner"],
            alarm=["i_alarm"],
        ),
    ],
)

# =====================================================================================================
# 4. Release with migration
# =====================================================================================================
begin("release")
node(
    "d_gha",
    OUT(50),
    "ops",
    "git-repository-light",
    "Pipeline",
    "deploy.yml",
    "deploy.yml and deploy-gitops.yml, called by Deploy DEV (started by hand) or Deploy PROD (push to main: a dry-run plan, then the real run). No official icon for GitHub: generic Git repository icon.",
)
node(
    "d_oidc",
    OTH(50),
    "auth",
    "iam-role",
    "OIDC role",
    "from GitHub",
    "The AWS role in the GitHub secret ROLE_ARN, assumed with the OIDC token of the run; no AWS keys are stored. It is defined outside this repository: its permissions are not in this code.",
)
node(
    "d_cfg",
    OTH(410),
    "ops",
    "git-repository-light",
    "Config repo",
    "values per env",
    "The configuration repository (another repository of the organization). The recording jobs write the controller version, the image digest and the chart commit there with a GitHub App token of one hour; no stack value is stored in it. No official icon for GitHub: generic Git repository icon.",
)
node(
    "d_cfn",
    R(50),
    "ops",
    "cloudformation",
    "CloudFormation",
    "guarded change sets",
    "scripts/cfn_deploy.py deploys the stacks of templates/stacks.json in order with change sets; a removal or replacement that is not allowed for that unit stops the run before execution.",
)
node(
    "d_ecr",
    R(122),
    "data",
    "ecr",
    "ECR repository",
    "immutable tags",
    "ecr-useast2-oecalc-eks-<env>: one image for every workload, scan on push, immutable tags, keep the last 10. Deployments use the digest only.",
)
node(
    "d_argo",
    R(194),
    "ops",
    "eks",
    "Argo CD",
    "EKS capability",
    "The managed Argo CD of the argocd stack (AWS::EKS::Capability, namespace argocd), outside the VPC. It reads this repository and the configuration repository through the GitHub connection of the accounts baseline and syncs the Applications root, platform and calculator.",
)
node(
    "d_cb",
    A(146),
    "ops",
    "codebuild",
    "CodeBuild",
    "private subnets",
    "cbp-useast2-oecalc-eks-deploy-<env> (deploy stack): ARM small, one build at a time, 30 minute timeout, fixed buildspec (scripts/buildspec.yml) with the commands addons, register, status and unregister. The source archive comes from the SAM artifact bucket with its SHA-256.",
)
node(
    "d_api",
    EL(146),
    "ops",
    "eks",
    "EKS API",
    "private endpoint",
    "Kubernetes API of eksc-useast2-oecalc-<env>: private endpoint only, authentication mode API. The cluster security group admits 443 from CodeBuild and the bastion; Argo CD reaches it as a managed capability.",
)
node(
    "d_job",
    NS(0),
    "compute",
    "generic-application-light",
    "Migration Job",
    "PreSync hook",
    "Job from chart/templates/migrate-job.yaml: Argo CD PreSync hook, wave 0, recreated on every sync; backoffLimit 0, service account migrate.",
)
node(
    "d_np",
    NS(1),
    "ops",
    "firewall-light",
    "migrate-network",
    "NetworkPolicy",
    "chart/templates/migrate-networkpolicy.yaml: PreSync hook, wave -1, before the Job. Egress of the Job only (DNS, database port, HTTPS outside the VPC, the identity agent), no ingress. No official icon for a NetworkPolicy: generic firewall icon.",
)
node(
    "d_app",
    NS(2),
    "ops",
    "documents-light",
    "Application",
    "calculator",
    "Argo CD Application calculator (chart/ at the recorded commit, image by digest): Deployments, Services, HPAs, PodDisruptionBudgets (prod), NetworkPolicies, service accounts, quota and the two Ingress objects. No official icon for an Argo CD Application: generic documents icon.",
)
node(
    "d_sec",
    R(266),
    "data",
    "secrets-manager",
    "Secrets Manager",
    "master + app secret",
    "The migrate role may read the master secret (managed by RDS) and the application secret, to create and update the user calc_app. Its credentials come from the Pod Identity agent of the node.",
)
node(
    "d_db",
    D(538),
    "data",
    "rds",
    "PostgreSQL 17",
    "no proxy",
    "The Job connects to the instance endpoint (not the proxy) with the master user and applies src/backend/migrations in order.",
)
node(
    "d_ssm",
    R(482),
    "data",
    "ssm-parameter-store",
    "SSM parameters",
    "api-backends/eks",
    "/oecalc/<env>/api-backends/eks/dns-name and hosted-zone-id, written by scripts/argocd_status.sh (command status of the calculator) once the Ingress has an address; only the CodeBuild role may write that path. shared-resources reads them to build its weighted record.",
)
edge("d_gha_oidc", "d_gha", "d_oidc", "event", "", fromSide="r", toSide="l")
edge("d_oidc_cfn", "d_oidc", "d_cfn", "control", "change sets", fromSide="r", toSide="l", labelAt=0.5)
edge(
    "d_oidc_ecr",
    "d_oidc",
    "d_ecr",
    "control",
    "push image",
    fromSide="r",
    toSide="l",
    fromAt=0.8,
    via=[[1154, 95]],
    labelAt=0.6,
)
edge("d_oidc_cb", "d_oidc", "d_cb", "control", "StartBuild", fromSide="b", toSide="l", fromAt=0.85, labelAt=0.72)
edge("d_cb_api", "d_cb", "d_api", "control", "", fromSide="r", toSide="l")
edge("d_gha_cfg", "d_gha", "d_cfg", "control", "record", fromSide="b", toSide="l", fromAt=0.5, labelAt=0.8)
edge(
    "d_argo_cfg",
    "d_argo",
    "d_cfg",
    "call",
    "read through the connection",
    fromSide="r",
    toSide="r",
    via=[[1378, 222], [1378, 652], [362, 652], [362, 438]],
    labelAt=0.5,
)
edge("d_argo_api", "d_argo", "d_api", "control", "sync", fromSide="l", toSide="t", fromAt=0.5, toAt=0.8, labelAt=0.3)
edge("d_api_np", "d_api", "d_np", "control", "wave -1", fromSide="b", toSide="l", fromAt=0.5, labelAt=0.85)
edge("d_api_job", "d_api", "d_job", "control", "wave 0", fromSide="b", toSide="l", fromAt=0.8, labelAt=0.75)
edge("d_api_app", "d_api", "d_app", "control", "sync", fromSide="b", toSide="l", fromAt=0.2, labelAt=0.85)
edge("d_job_sec", "d_job", "d_sec", "call", "read secrets", fromSide="r", toSide="l", labelAt=0.75)
edge("d_job_db", "d_job", "d_db", "call", "SQL, master user", fromSide="r", toSide="l", fromAt=0.85, labelAt=0.6)
edge(
    "d_cb_ssm", "d_cb", "d_ssm", "control", "register load balancer", fromSide="b", toSide="l", fromAt=0.85, labelAt=0.7
)
scene(
    "4. Release with migration",
    "A deployment of dev or prod since spec 002: stacks and image, then CodeBuild registers the environment with Argo CD, the pipeline records the release in the configuration repository, and Argo CD syncs it: migration hook first, then the pods.",
    [
        step(
            "The workflow gets a short-lived AWS role",
            "Deploy checks the Argo CD inputs, then exchanges the GitHub OIDC token of the run for the role in the ROLE_ARN secret; no AWS keys are stored. It checks the target account and that Terraform owns nothing in the environment.",
            flow=["d_gha_oidc"],
        ),
        step(
            "Stacks change only through guarded change sets",
            "scripts/cfn_deploy.py deploys security through argocd with change sets; a removal or replacement that is not allowed for that unit stops the run before anything is executed. The argocd stack creates the Argo CD capability. prod runs the same change sets as a dry run first.",
            flow=["d_oidc_cfn"],
        ),
        step(
            "Autoscaler, then the image",
            "A CodeBuild run (command addons) installs only the Cluster Autoscaler, the last Helm release of the build (until spec 003). The image is then built for arm64, pushed with an immutable tag and referenced from here on by its digest only.",
            flow=["d_oidc_ecr"],
        ),
        step(
            "CodeBuild registers the environment",
            "StartBuild with command register: the build verifies the SHA-256 of the source archive and runs scripts/argocd_register.sh against the private API. It reads every stack value itself and applies namespaces, RBAC, the cluster Secret, the AppProjects, the notifications and the root Application.",
            flow=["d_oidc_cb", "d_cb_api"],
        ),
        step(
            "The release is recorded in Git",
            "The recording jobs commit to the configuration repository with a GitHub App token of one hour: first the controller version (and a status build waits for the platform Application), then the image digest and the chart commit.",
            flow=["d_gha_cfg"],
        ),
        step(
            "Argo CD reads the commit and syncs",
            "The capability reads the configuration repository and the chart of this repository through the baseline GitHub connection, and syncs the calculator Application on the cluster. The pipeline never runs helm or kubectl for the calculator.",
            flow=["d_argo_cfg", "~d_argo_cfg", "d_argo_api"],
        ),
        step(
            "The policy first, then the migration Job",
            "The PreSync hooks run in waves: the service account migrate (-2), the migrate-network policy (-1) and the Job (0). The policy must exist before the Job starts, because the namespace denies all traffic by default.",
            flow=["d_api_np", "d_api_job"],
        ),
        step(
            "The Job migrates the database directly",
            "With credentials of the migrate role from Pod Identity, the Job reads the secrets, connects straight to the instance with the master user, applies the versioned SQL files and sets up the user calc_app. A failed Job fails the sync and the pods are not changed.",
            flow=["d_job_sec", "d_job_db"],
            nodes={"d_job": {"badge": "SUCCEEDED", "bk": "ok"}},
        ),
        step(
            "Rollout, wait, registration",
            "Argo CD rolls out the pods. A status build waits until the Application is Synced and Healthy and the Ingress has an address, then publishes the load balancer for shared-resources. The alarms stack is deployed last, by the job finish.",
            flow=["d_api_app", "d_cb_ssm"],
            nodes={"d_app": {"badge": "SYNCED", "bk": "ok"}},
        ),
    ],
)


# =====================================================================================================
# 5. Release failure (missing migrate policy, fixed in commit 9e22e2f)
# =====================================================================================================
begin("relfail")
node(
    "f_cb",
    A(146),
    "ops",
    "codebuild",
    "CodeBuild",
    "command deploy",
    "The deployment build of that time, running scripts/helm_deploy.sh (removed by spec 002: Argo CD deploys now).",
)
node(
    "f_api",
    EL(146),
    "ops",
    "eks",
    "EKS API",
    "private endpoint",
    "Kubernetes API of the cluster, reached on 443 from the build.",
)
node(
    "f_agent",
    ET(),
    "auth",
    "iam-temporary-security-credential",
    "Identity agent",
    "add-on, per node",
    "The Pod Identity agent on the node; the only source of AWS credentials for a pod.",
)
node(
    "f_job",
    NS(0),
    "compute",
    "generic-application-light",
    "Migration Job",
    "migrate-r<run id>",
    "The migration Job of the second and later deployments.",
)
node(
    "f_np",
    NS(1),
    "ops",
    "firewall-light",
    "migrate-network",
    "NetworkPolicy",
    "Before the fix this policy was rendered by networkpolicy.yaml only when migrate.enabled was true; the release is installed with migrate.enabled=false, so the release did not contain it and nothing applied it before the Job.",
)
node(
    "f_helm",
    NS(2),
    "ops",
    "documents-light",
    "Helm release",
    "calculator",
    "The release calculator of that time. A failed migration stopped scripts/helm_deploy.sh (since removed) before helm upgrade, so the release stayed as it was.",
    badge="REVISION 1",
    bk="ok",
)
node(
    "f_deny",
    NS(3),
    "ops",
    "firewall-light",
    "default-deny-all",
    "NetworkPolicy",
    "Selects every pod of the namespace (podSelector {}) and denies all ingress and egress; only the per-workload policies open what each pod needs.",
)
node(
    "f_sec",
    R(250),
    "data",
    "secrets-manager",
    "Secrets Manager",
    "master + app secret",
    "The secrets the Job needs; it can only read them with credentials from the agent.",
)
node("f_db", D(538), "data", "rds", "PostgreSQL 17", "no proxy", "The database the Job migrates.")
edge("f_cb_api", "f_cb", "f_api", "call", "", fromSide="r", toSide="l")
edge("f_api_job", "f_api", "f_job", "control", "apply Job", fromSide="b", toSide="l", fromAt=0.8, labelAt=0.75)
edge("f_api_np", "f_api", "f_np", "control", "apply", fromSide="b", toSide="l", fromAt=0.5, labelAt=0.85)
edge(
    "f_deny_job",
    "f_deny",
    "f_job",
    "alert",
    "deny all",
    fromSide="l",
    toSide="l",
    fromAt=0.7,
    toAt=0.75,
    labelAt=0.5,
    labelSide=-1,
)
edge("f_job_agent", "f_job", "f_agent", "call", "credentials", fromSide="t", toSide="b", fromAt=0.9, toAt=0.9)
edge("f_job_sec", "f_job", "f_sec", "call", "read secrets", fromSide="r", toSide="l", fromAt=0.3, labelAt=0.75)
edge("f_job_db", "f_job", "f_db", "call", "SQL", fromSide="r", toSide="l", fromAt=0.6, labelAt=0.6)
edge("f_helm_np", "f_helm", "f_np", "event", "adopts", fromSide="t", toSide="b", fromAt=0.3, toAt=0.3, labelSide=-1)
scene(
    "5. Release failure (fixed)",
    "What broke the dev releases after the first one, why the release itself stayed safe, and the fix of commit 9e22e2f. This happened on the Helm path that spec 002 replaced with Argo CD.",
    [
        step(
            "The first release adds a default deny",
            "The first helm install created default-deny-all and one allow policy per workload. The migrate policy was rendered only when migrate.enabled was true, and the release is always installed with migrate.enabled=false, so it was not part of the release.",
            nodes={"f_np": {"badge": "MISSING", "bk": "bad"}},
            pulse=["f_deny"],
        ),
        step(
            "The next deployment applies the Job alone",
            "The script of that time applied the namespace, the service accounts and the migration Job, but no policy for the Job.",
            flow=["f_cb_api", "f_api_job"],
        ),
        step(
            "Every egress of the Job is denied",
            "default-deny-all selects every pod of the namespace and no allow policy selected the Job. Its first call, to the identity agent for AWS credentials, was dropped.",
            flow=["f_deny_job", "!f_job_agent"],
        ),
        step(
            "No credentials, no secrets, no database",
            "The Job could not get its AWS credentials because its egress was blocked, so it could not read the secrets; DNS and the database were blocked as well. With backoffLimit 0 the Job failed at once.",
            nodes={"f_job": {"mode": "down", "badge": "FAILED", "bk": "bad"}},
            flow=[["!f_job_sec", "!f_job_db"]],
            alarm=["f_job"],
        ),
        step(
            "The deployment stopped before the release",
            "helm_deploy.sh (the script of that time) saw the failed Job, printed its log and exited with 'migration failed, the release was not touched'. The release stayed at revision 1: the safe outcome by design.",
            nodes={"f_cb": {"badge": "FAILED", "bk": "bad"}},
            pulse=["f_helm"],
        ),
        step(
            "The fix: the policy is part of every release",
            "migrate-networkpolicy.yaml was made unconditional and applied together with the Job, before it starts. Since spec 002 it is an Argo CD PreSync hook of wave -1, after the service account and before the Job (wave 0), in every sync.",
            nodes={
                "f_np": {"mode": "normal", "badge": "APPLIED", "bk": "ok"},
                "f_job": {"mode": "normal", "badge": ""},
                "f_cb": {"badge": ""},
            },
            edges={"f_api_np": "on", "f_helm_np": "on"},
            flow=["f_api_np", "f_helm_np"],
        ),
        step(
            "With the policy the Job succeeds",
            "The Job now reaches the agent, Secrets Manager and the database, and the next deployment moved the release to revision 2.",
            nodes={"f_job": {"badge": "SUCCEEDED", "bk": "ok"}, "f_helm": {"badge": "REVISION 2", "bk": "ok"}},
            flow=["f_job_agent", "~f_job_agent", ["f_job_sec", "f_job_db"]],
        ),
        step(
            "The rule to remember",
            "Under a default deny, every new kind of pod needs its own allow policy, applied before the pod starts. Chart tests check that the policy is rendered whatever migrate.enabled says and that its hook wave comes before the Job.",
            pulse=["f_np", "f_deny"],
        ),
    ],
    late=("f_api_np", "f_helm_np"),
    start={"nodes": {"f_np": {"mode": "down"}}},
)

# =====================================================================================================
# 6. EKS governance: the layers
# =====================================================================================================
begin("govern")
node(
    "g_gha",
    OUT(50),
    "ops",
    "git-repository-light",
    "Pipeline",
    "GitHub Actions",
    "The deployment workflows. The only actor that changes AWS resources or Kubernetes objects of this project.",
)
node(
    "g_owner",
    OUT(338),
    "client",
    "user-light",
    "Owner",
    "via bastion",
    "The owner, reading the cluster from the bastion (dev only).",
)
node(
    "g_iam",
    R(50),
    "auth",
    "iam-role",
    "IAM roles",
    "layer 1: identity",
    "GitHub deployment role (OIDC, other repository), CodeBuild service role, bastion instance role, and one role per workload (lbc, autoscaler, calc, history, migrate, ingest) that only EKS Pod Identity may assume.",
)
node(
    "g_cfn",
    R(194),
    "ops",
    "cloudformation",
    "CloudFormation",
    "layer 2: AWS side",
    "Cluster, access entries, Pod Identity associations, managed add-ons and roles are resources of the cluster, deploy, bastion and storage stacks, changed by guarded change sets by convention. Not enforced: the GitHub deployment role has PowerUserAccess, which also allows these EKS calls outside CloudFormation.",
)
node(
    "g_api",
    EL(146),
    "ops",
    "eks",
    "API endpoint",
    "layer 3: network",
    "EndpointPublicAccess false. This repository adds two rules to the cluster security group: 443 from the CodeBuild security group (deploy stack) and from the bastion security group (bastion stack). The nodes are also members of that group (cluster.yaml launch template), and its own EKS rule admits traffic between members, so nodes and their pods reach the endpoint too; a pod is stopped by its NetworkPolicy, whose 443 rule excludes the VPC range.",
)
node(
    "g_ae",
    EL(218),
    "auth",
    "iam-permissions",
    "Access entries",
    "layer 4: entries",
    "AuthenticationMode API, BootstrapClusterCreatorAdminPermissions false. Entries: CodeBuild role with AmazonEKSClusterAdminPolicy (cluster); bastion role with AmazonEKSViewPolicy (cluster) and the group calc-operator-readonly; the Argo CD capability role, whose entry the capability creates itself (not a template resource). Generic IAM permissions icon.",
)
node(
    "g_rbac",
    EL(290),
    "auth",
    "credentials-light",
    "Kubernetes RBAC",
    "layer 5: rights",
    "Access policies grant Kubernetes permissions; chart-addons/operator-rbac.yaml binds the group calc-operator-readonly to a ClusterRole that reads nodes and node metrics; gitops/rbac binds the Argo CD capability role to its Roles and ClusterRoles (applied by register). No official icon: generic credentials icon.",
)
node(
    "g_addons",
    EL(362),
    "ops",
    "eks",
    "Managed add-ons",
    "owned by CFN",
    "vpc-cni (network policy on), kube-proxy, eks-pod-identity-agent, coredns, metrics-server: EKS add-ons of the cluster stack at pinned versions, ResolveConflicts OVERWRITE.",
)
node(
    "g_pia",
    EL(434),
    "auth",
    "iam-temporary-security-credential",
    "Pod Identity",
    "layer 8: AWS",
    "Pod Identity associations (cluster and storage stacks): aws-load-balancer-controller/aws-load-balancer-controller, kube-system/cluster-autoscaler, calculator/calc, calculator/history, calculator/migrate, calculator/ingest, each to its own role.",
)
node(
    "g_adm",
    NS(0),
    "ops",
    "shield-light",
    "Namespace rules",
    "layer 6: admission",
    "Pod Security restricted (enforce, audit, warn), ResourceQuota calculator-quota and LimitRange calculator-limits. No official icon: generic shield icon.",
)
node(
    "g_sa",
    NS(1),
    "auth",
    "authenticated-user-light",
    "Service accounts",
    "no API token",
    "One service account per identity, automountServiceAccountToken false. No official icon: generic authenticated user icon.",
)
node(
    "g_helm",
    NS(2),
    "ops",
    "documents-light",
    "Argo CD and Helm",
    "layer 7: ownership",
    "Argo CD Applications calculator (namespace calculator) and platform (the load balancer controller in namespace aws-load-balancer-controller, and the operator RBAC); the Helm release cluster-autoscaler (kube-system), installed by CodeBuild with --atomic. No official icon: generic documents icon.",
)
node(
    "g_np",
    NS(3),
    "ops",
    "firewall-light",
    "NetworkPolicies",
    "layer 8: pod traffic",
    "default-deny-all plus one policy per workload (add, sub, mul, div, history, ingest, migrate), enforced by the VPC CNI network policy agent.",
)
node(
    "g_pod",
    NS(4),
    "compute",
    "generic-application-light",
    "A pod",
    "running workload",
    "Any workload pod of the namespace calculator.",
)
scene(
    "6. EKS governance: layers",
    "Who can change the cluster and through which control. Every change passes these layers in this order; the next three tabs follow one actor each.",
    [
        step(
            "Three kinds of actor",
            "The deployment pipeline (through CodeBuild and the Argo CD capability), the owner through the bastion, and the running pods. The nodes (kubelet) and the cluster controllers also call the API with their own RBAC. There is no public API endpoint and no console or laptop access to Kubernetes.",
            pulse=["g_gha", "g_owner", "g_pod"],
        ),
        step(
            "Layer 1: AWS identity (IAM)",
            "Every actor is first an IAM principal: the GitHub deployment role (OIDC, defined in another repository), the CodeBuild service role (trusts only this build project), the bastion instance role, and one role per workload that only EKS Pod Identity can assume.",
            pulse=["g_iam"],
        ),
        step(
            "Layer 2: CloudFormation owns the AWS side",
            "The cluster settings, access entries, Pod Identity associations, managed add-ons and every role are template resources, changed by deploying a change set whose guard stops removals and replacements. This is a convention, not an enforced control: the GitHub role's PowerUserAccess also allows those EKS calls directly.",
            pulse=["g_cfn"],
        ),
        step(
            "Layer 3: a private network path",
            "The API endpoint is private only. This repository adds 443 rules for two security groups, the CodeBuild project's and the bastion's; the group's own rule also admits the nodes, which are members of it. Pods on those nodes are kept away by their NetworkPolicy, not by the security group.",
            pulse=["g_api"],
        ),
        step(
            "Layer 4: EKS access entries",
            "Authentication mode API: no aws-auth ConfigMap, no automatic admin for whoever created the cluster. Three entries exist: CodeBuild as cluster admin, the bastion as viewer and the Argo CD capability role, created by the capability; any other IAM principal is unknown to Kubernetes.",
            pulse=["g_ae"],
        ),
        step(
            "Layer 5: Kubernetes authorization",
            "Access policies become Kubernetes permissions, one ClusterRole binding lets the bastion group read nodes, and the RBAC of gitops/rbac limits what Argo CD may write. Workloads run as the service accounts calc, history, migrate and ingest, which mount no API token.",
            pulse=["g_rbac", "g_sa"],
        ),
        step(
            "Layer 6: namespace rules at admission",
            "The namespace calculator enforces Pod Security restricted plus a ResourceQuota and a LimitRange. Even the cluster admin cannot start a privileged, root or oversized pod there.",
            pulse=["g_adm"],
        ),
        step(
            "Layer 7: who owns each object",
            "Argo CD owns the calculator and the load balancer controller (Applications calculator and platform); Helm, through CodeBuild, owns only the Cluster Autoscaler in kube-system. CloudFormation owns the EKS managed add-ons (vpc-cni, kube-proxy, coredns, Pod Identity agent, metrics-server) at pinned versions.",
            pulse=["g_helm", "g_addons"],
        ),
        step(
            "Layer 8: what a running pod may do",
            "NetworkPolicies deny all traffic in the namespace and then allow, per workload, only what it uses. Pod Identity associations give each service account its own narrow IAM role.",
            pulse=["g_np", "g_pia"],
        ),
    ],
)

# =====================================================================================================
# 7. Governance: the pipeline
# =====================================================================================================
begin("govpipe")
node(
    "p_gha",
    OUT(50),
    "ops",
    "git-repository-light",
    "Pipeline",
    "DEV and PROD",
    "Deploy DEV is started by hand (workflow_dispatch); Deploy PROD runs on push to main, a dry-run plan job first. deploy.yml refuses prod outside main and checks the target account.",
)
node(
    "p_oidc",
    OTH(50),
    "auth",
    "iam-role",
    "OIDC role",
    "from GitHub",
    "Assumed with the OIDC token of the run (secret ROLE_ARN). Defined outside this repository; the comments of deploy.yml and templates/deploy.yaml say it has PowerUserAccess.",
)
node(
    "p_cfn",
    R(50),
    "ops",
    "cloudformation",
    "CloudFormation",
    "guarded change sets",
    "Owns the AWS side of the cluster. Units in templates/stacks.json; allowRemoval and allowReplacement list the only exceptions of the guard (deploy: the retired build-failed rule and its queue; bastion: its instance).",
)
node(
    "p_cb",
    A(146),
    "ops",
    "codebuild",
    "CodeBuild",
    "role: deploy",
    "The build project in the private subnets. Its service role trusts codebuild.amazonaws.com for this project only (aws:SourceArn), so GitHub cannot assume it.",
)
node(
    "p_api",
    EL(146),
    "ops",
    "eks",
    "EKS API",
    "private endpoint",
    "Reached on 443 through the cluster security group rule ClusterFromBuildIngress (deploy stack).",
)
node(
    "p_ae",
    EL(218),
    "auth",
    "iam-permissions",
    "Access entry",
    "deploy: admin",
    "DeployAccessEntry: the CodeBuild role with AmazonEKSClusterAdminPolicy, scope cluster. The only administrator of the cluster.",
)
node(
    "p_eksadd",
    EL(362),
    "ops",
    "eks",
    "Managed add-ons",
    "cluster stack",
    "vpc-cni, kube-proxy, eks-pod-identity-agent, coredns, metrics-server: changed by a change set of the cluster stack, never by Helm or kubectl.",
)
node(
    "p_lbc",
    EL(506),
    "ops",
    "documents-light",
    "Helm add-on",
    "kube-system",
    "cluster-autoscaler (chart 9.59.0), archive checked by SHA-256 before install (scripts/helm_addons.sh): the only release the build still installs, until spec 003. The load balancer controller and chart-addons/operator-rbac.yaml are synced by Argo CD (Application platform).",
)
node(
    "p_adm",
    NS(0),
    "ops",
    "shield-light",
    "Namespace rules",
    "Pod Security",
    "Pod Security restricted (enforce, audit, warn), ResourceQuota and LimitRange of the namespace calculator.",
)
node(
    "p_helm",
    NS(2),
    "ops",
    "documents-light",
    "Application",
    "calculator",
    "Argo CD Application calculator, synced from chart/ at the recorded commit; the build only registers the root Application and waits. No official icon: generic documents icon.",
)
edge("p_gha_oidc", "p_gha", "p_oidc", "event", "", fromSide="r", toSide="l")
edge("p_oidc_cfn", "p_oidc", "p_cfn", "control", "change sets", fromSide="r", toSide="l", labelAt=0.5)
edge(
    "p_cfn_api",
    "p_cfn",
    "p_api",
    "control",
    "cluster settings, entries, add-ons",
    fromSide="l",
    toSide="t",
    fromAt=0.8,
    toAt=0.85,
    labelAt=0.3,
)
edge("p_oidc_cb", "p_oidc", "p_cb", "control", "StartBuild", fromSide="b", toSide="l", fromAt=0.85, labelAt=0.72)
edge("p_cb_api", "p_cb", "p_api", "call", "", fromSide="r", toSide="l")
edge("p_api_ae", "p_api", "p_ae", "event", "access entry", fromSide="b", toSide="t", labelSide=-1)
edge("p_ae_lbc", "p_ae", "p_lbc", "control", "addons", fromSide="l", toSide="l", labelAt=0.5, labelSide=-1)
edge(
    "p_ae_adm",
    "p_ae",
    "p_adm",
    "control",
    "namespaces, RBAC",
    fromSide="r",
    toSide="l",
    fromAt=0.2,
    toAt=0.2,
    labelAt=0.3,
)
edge("p_ae_helm", "p_ae", "p_helm", "control", "root Application", fromSide="r", toSide="l", fromAt=0.8, labelAt=0.8)
scene(
    "7. Governance: the pipeline",
    "The only actor that changes the cluster by design. It holds no Kubernetes rights itself: it changes AWS through change sets, hands its Kubernetes changes to CodeBuild, and leaves the calculator and the load balancer controller to Argo CD.",
    [
        step(
            "Only a workflow run deploys",
            "Deploy DEV is started by hand and Deploy PROD runs on push to main, with a dry-run plan job first. prod is refused outside main, and every run checks the target account before any change.",
            pulse=["p_gha"],
        ),
        step(
            "Layer 1: the OIDC role",
            "GitHub exchanges the OIDC token of the run for the role in the ROLE_ARN secret. That role is defined outside this repository; the comments here say it has PowerUserAccess.",
            flow=["p_gha_oidc"],
        ),
        step(
            "Layer 2: AWS-side changes are change sets",
            "Cluster settings, access entries, Pod Identity associations and managed add-on versions are changed by deploying a stack; a removal or replacement in the change set stops the run. Limit: this is a convention, since PowerUserAccess also allows eks:CreateAccessEntry, AssociateAccessPolicy, UpdateClusterConfig (which could open the endpoint) and UpdateAddon outside CloudFormation.",
            flow=["p_oidc_cfn", "p_cfn_api"],
            pulse=["p_ae", "p_eksadd"],
        ),
        step(
            "The role itself cannot reach Kubernetes",
            "The GitHub role has no access entry and the endpoint is not reachable from the runners, so the pipeline starts the CodeBuild project for its Kubernetes changes. Limit: whoever holds StartBuild can override the buildspec; the control is who holds it, recorded in CloudTrail.",
            flow=["p_oidc_cb"],
        ),
        step(
            "Layer 3: the build runs inside the VPC",
            "The build runs in the private subnets with its own security group, one of the two the cluster security group admits on 443.",
            flow=["p_cb_api"],
        ),
        step(
            "Layer 4: the access entry makes it admin",
            "The CodeBuild role's access entry carries AmazonEKSClusterAdminPolicy for the whole cluster: it is the only cluster administrator. The Argo CD capability gets narrower rights from the RBAC that register applies.",
            flow=["p_api_ae"],
        ),
        step(
            "addons: the Cluster Autoscaler",
            "The addons command installs only the Cluster Autoscaler, from a chart archive pinned by SHA-256 (temporary until spec 003). An autoscaler of another minor version stops prod unless the owner accepted the skew.",
            flow=["p_ae_lbc"],
        ),
        step(
            "register: hand over to Argo CD",
            "The register command creates the namespaces with Pod Security labels, the RBAC of the Argo CD capability, the cluster Secret, the AppProjects and the root Application. Argo CD then syncs the calculator and the controller; the build only waits (status) and, at destroy, unregisters.",
            flow=["p_ae_adm", "p_ae_helm"],
        ),
        step(
            "Admission still applies to the admin",
            "Cluster admin does not bypass Pod Security: a privileged or root pod in calculator is rejected, and the ResourceQuota caps what the release can request.",
            pulse=["p_adm"],
        ),
    ],
)

# =====================================================================================================
# 8. Governance: the owner through the bastion
# =====================================================================================================
begin("govowner")
node(
    "o_gha",
    OUT(50),
    "ops",
    "git-repository-light",
    "Pipeline",
    "GitHub Actions",
    "The way the owner changes the cluster: change the code, then run the workflow.",
)
node(
    "o_owner",
    OUT(506),
    "client",
    "user-light",
    "Owner",
    "AWS CLI",
    "Needs IAM permission to use Session Manager in the account; those permissions are not defined in this repository.",
)
node(
    "o_ssm",
    {**B(0, 0), "w": 200},
    "ops",
    "ssm-session-manager",
    "Session Manager",
    "preferences document",
    "ssmd-useast2-oecalc-eks-bastion-<env>: sessions streamed to an encrypted log group, 20 minute idle timeout, 60 minute maximum, KUBECONFIG preset.",
)
node(
    "o_logs",
    B(2, 0),
    "data",
    "cw-logs",
    "Session logs",
    "encrypted",
    "/aws/ssm/session/useast2-oecalc-eks-bastion-<env>, encrypted with the data key.",
)
node(
    "o_bas",
    A(506),
    "compute",
    "ec2-instance",
    "Bastion",
    "no inbound rule",
    "ec2-useast2-oecalc-eks-bastion-<env>: private subnet, no public IP, no key pair, security group without ingress. Role: AmazonSSMManagedInstanceCore, eks:DescribeCluster, session log writes. kubectl, helm, k9s installed at first boot.",
)
node(
    "o_api",
    EL(146),
    "ops",
    "eks",
    "EKS API",
    "private endpoint",
    "Reached on 443 through ClusterFromBastionIngress (bastion stack).",
)
node(
    "o_ae",
    EL(290),
    "auth",
    "iam-permissions",
    "Access entry",
    "bastion: view",
    "BastionAccessEntry: AmazonEKSViewPolicy for the cluster and the group calc-operator-readonly. With BastionWriteAccess=true (default false) it adds AmazonEKSEditPolicy in the namespace calculator only.",
)
node(
    "o_rbac",
    EL(362),
    "auth",
    "credentials-light",
    "Group binding",
    "nodes, read only",
    "ClusterRole and ClusterRoleBinding calc-operator-nodes-readonly (chart-addons/operator-rbac.yaml): get, list, watch nodes; read node and pod metrics.",
)
node(
    "o_pods",
    NS(2),
    "compute",
    "generic-application-light",
    "Pods and logs",
    "namespace calculator",
    "What the owner reads: pods, deployments, events, logs. Pod logs are not shipped to CloudWatch, so the bastion is where they are read.",
)
edge("o_owner_ssm", "o_owner", "o_ssm", "call", "start-session", fromSide="b", toSide="l", labelAt=0.3)
edge("o_ssm_bas", "o_ssm", "o_bas", "call", "shell", fromSide="t", toSide="b", fromAt=0.5, toAt=0.4667, labelSide=-1)
edge("o_ssm_logs", "o_ssm", "o_logs", "data", "", fromSide="r", toSide="l")
edge("o_bas_api", "o_bas", "o_api", "call", "kubectl, 443", fromSide="t", toSide="l", labelAt=0.5)
edge("o_api_ae", "o_api", "o_ae", "event", "access entry", fromSide="b", toSide="t", labelSide=-1)
edge("o_ae_rbac", "o_ae", "o_rbac", "event", "group", fromSide="b", toSide="t", labelSide=-1)
edge("o_ae_pods", "o_ae", "o_pods", "call", "get, logs", fromSide="r", toSide="l", labelAt=0.85)
edge("o_owner_gha", "o_owner", "o_gha", "control", "run the workflow", fromSide="t", toSide="b", labelAt=0.5)
scene(
    "8. Governance: the owner",
    "The owner reads the cluster from the bastion in dev; changes go through the pipeline.",
    [
        step(
            "A session, not an open port",
            "The owner starts a Session Manager session with the bastion's preferences document. The bastion has no public IP, no key pair and no inbound rule.",
            flow=["o_owner_ssm", "o_ssm_bas"],
        ),
        step(
            "Every session is recorded",
            "The document streams the session to an encrypted log group, closes it after 20 idle minutes and ends it after 60 minutes.",
            flow=["o_ssm_logs"],
        ),
        step(
            "Layer 1: a narrow instance role",
            "The bastion role holds the standard Session Manager policy, eks:DescribeCluster for the kubeconfig and the session log writes. None of this project's resources can be changed with it.",
            pulse=["o_bas"],
        ),
        step(
            "Layer 3: 443 from the bastion group",
            "The bastion stack adds one rule to the cluster security group, 443 from the bastion's security group, so kubectl reaches the private endpoint.",
            flow=["o_bas_api"],
        ),
        step(
            "Layer 4: a read-only access entry",
            "The bastion role's entry carries AmazonEKSViewPolicy for the cluster: it reads pods, deployments, events and logs, but not Secrets.",
            flow=["o_api_ae", "o_ae_pods", "~o_ae_pods"],
        ),
        step(
            "Layer 5: nodes need their own grant",
            "The view policy does not cover nodes, so the entry also puts the role in the group calc-operator-readonly, which a ClusterRole binding lets read nodes and node metrics.",
            flow=["o_ae_rbac"],
        ),
        step(
            "Writes are refused",
            "kubectl delete, edit or scale from the bastion is forbidden. Edit rights exist only if the bastion stack is deployed with BastionWriteAccess=true, limited to the namespace calculator, and they would also allow reading that namespace's Secrets.",
            labels={"o_ae_pods": "delete, edit"},
            flow=["!o_ae_pods"],
        ),
        step(
            "Changes go through the pipeline",
            "To change the cluster the owner changes the code and runs Deploy DEV; the change then passes every layer of the pipeline tab.",
            labels={"o_ae_pods": "get, logs"},
            flow=["o_owner_gha"],
        ),
        step(
            "dev only",
            "EnableBastion is true in dev and false in prod, so prod has no interactive access to Kubernetes at all.",
            nodes={"o_bas": {"badge": "DEV ONLY", "bk": "info"}},
            pulse=["o_bas"],
        ),
    ],
)

# =====================================================================================================
# 9. Governance: a pod
# =====================================================================================================
begin("govpod")
node(
    "q_alb",
    A(250),
    "edge",
    "alb",
    "Load balancer",
    "public subnets",
    "The only allowed source of traffic to the API pods.",
)
node(
    "q_api",
    EL(146),
    "ops",
    "eks",
    "EKS API",
    "private endpoint",
    "The Kubernetes API, inside the VPC. A pod has neither a token nor a network path to it.",
)
node(
    "q_pia",
    EL(434),
    "auth",
    "iam-temporary-security-credential",
    "Association",
    "calculator/calc",
    "CalcAssociation (cluster stack): namespace calculator, service account calc, role iamr-useast2-oecalc-eks-calc-<env>. No annotation on the service account is needed.",
)
node(
    "q_agent",
    ET(),
    "auth",
    "iam-temporary-security-credential",
    "Identity agent",
    "add-on, per node",
    "eks-pod-identity-agent, reached by the pod on the node-local agent address, port 80 (the podIdentity egress rule).",
)
node(
    "q_pod",
    NS(0),
    "compute",
    "generic-application-light",
    "add pod",
    "service account calc",
    "Runs as user 10001, read-only root filesystem, no privilege escalation, all capabilities dropped, seccomp RuntimeDefault; automountServiceAccountToken false.",
)
node(
    "q_sa",
    NS(1),
    "auth",
    "authenticated-user-light",
    "Service account",
    "calc, no API token",
    "calc is shared by add, sub, mul and div. automountServiceAccountToken false on the account and on the pod.",
)
node(
    "q_np",
    NS(2),
    "ops",
    "firewall-light",
    "add-network",
    "+ default-deny-all",
    "Ingress: the two load balancer subnets on 8443. Egress: dns, database (5432 to the database subnets), aws (443 to any address outside the VPC range), podIdentity.",
)
node(
    "q_role",
    R(122),
    "auth",
    "iam-role",
    "IAM role calc",
    "Pod Identity only",
    "Trust: pods.eks.amazonaws.com, same account. Permissions: read the application secret, publish to the alerts topic, use the data key only through those two services.",
)
node(
    "q_sec",
    R(250),
    "data",
    "secrets-manager",
    "App secret",
    "calc_app password",
    "sm-useast2-oecalc-eks-app-<env>, read with the calc role.",
)
node(
    "q_msec",
    R(322),
    "data",
    "secrets-manager",
    "Master secret",
    "managed by RDS",
    "Readable by the migrate role and the rotation function role. The calc role has no permission on it.",
)
node(
    "q_sns",
    R(394),
    "ops",
    "sns-topic",
    "Alerts topic",
    "publish only",
    "sns:Publish on the alerts topic, for the throttled error alerts.",
)
node(
    "q_proxy",
    D(466),
    "data",
    "rds-proxy-instance",
    "RDS Proxy",
    "5432, TLS",
    "Reached on 5432 inside the database subnets, as allowed by the database egress rule.",
)
edge("q_pia_sa", "q_pia", "q_sa", "event", "binds", fromSide="r", toSide="l", labelAt=0.3)
edge("q_pod_agent", "q_pod", "q_agent", "call", "credentials", fromSide="t", toSide="b", fromAt=0.9, toAt=0.9)
edge("q_agent_role", "q_agent", "q_role", "call", "assume role", fromSide="r", toSide="l", labelAt=0.3)
edge("q_pod_sec", "q_pod", "q_sec", "call", "read", fromSide="r", toSide="l", fromAt=0.5, labelAt=0.75)
edge("q_pod_msec", "q_pod", "q_msec", "call", "read", fromSide="r", toSide="l", fromAt=0.7, labelAt=0.85)
edge("q_pod_sns", "q_pod", "q_sns", "call", "publish", fromSide="r", toSide="l", fromAt=0.85, labelAt=0.85)
edge("q_pod_proxy", "q_pod", "q_proxy", "call", "5432", fromSide="r", toSide="l", fromAt=0.95, labelAt=0.8)
edge("q_alb_pod", "q_alb", "q_pod", "call", "8443", fromSide="r", toSide="l", fromAt=0.7, toAt=0.7, labelAt=0.2)
edge("q_pod_api", "q_pod", "q_api", "call", "443", fromSide="l", toSide="b", fromAt=0.2, labelAt=0.4)
scene(
    "9. Governance: a pod",
    "A running pod is an actor too. This is what the add pod can and cannot do, and which layer decides it.",
    [
        step(
            "An identity, not keys",
            "The add pod runs as service account calc and mounts no Kubernetes API token. The service account carries no annotation: the association lives in AWS.",
            pulse=["q_pod", "q_sa"],
        ),
        step(
            "The Pod Identity association",
            "The cluster stack links namespace calculator and service account calc to the IAM role calc. Only EKS Pod Identity of this account can assume that role.",
            flow=["q_pia_sa"],
        ),
        step(
            "Credentials from the node's agent",
            "The pod asks the identity agent on its node; the agent asks EKS, which checks the association and returns temporary credentials for the calc role.",
            flow=["q_pod_agent", "q_agent_role", "~q_agent_role", "~q_pod_agent"],
        ),
        step(
            "The role allows only what add needs",
            "With those credentials the pod can read the application secret and publish to the alerts topic, both with the data key through those services only.",
            flow=[["q_pod_sec", "q_pod_sns"]],
        ),
        step(
            "The master secret is out of reach",
            "The calc role has no permission on the master secret: among the workload roles only migrate may read it.",
            flow=["!q_pod_msec"],
        ),
        step(
            "Ingress: only from the load balancer",
            "add-network admits the two load balancer subnets on port 8443; default-deny-all refuses everything else.",
            flow=["q_alb_pod"],
            pulse=["q_np"],
        ),
        step(
            "Egress: four rules and nothing else",
            "DNS to CoreDNS, 5432 to the database subnets, 443 to addresses outside the VPC range, and the identity agent. The database is reached through RDS Proxy.",
            flow=["q_pod_proxy"],
            pulse=["q_np"],
        ),
        step(
            "The pod cannot change the cluster",
            "It has no service account token to call the Kubernetes API, and its egress rule excludes the VPC range on 443, where the private endpoint lives.",
            flow=["!q_pod_api"],
        ),
        step(
            "Pod Security keeps it unprivileged",
            "The namespace enforces Pod Security restricted: the pod runs as user 10001 with a read-only root filesystem, no privilege escalation and all capabilities dropped.",
            pulse=["q_pod"],
        ),
    ],
)
