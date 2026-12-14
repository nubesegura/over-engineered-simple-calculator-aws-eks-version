# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Stacks scene and the "Stacks and resources" table.

build.py reads templates/stacks.json and every template: each resource of a template must have exactly one entry in
RESOURCES (its plain purpose and the node where the page shows it), and the imports between stacks drawn in the
Stacks scene are taken from the Fn::ImportValue names of the templates, not from this file.
"""

from typing import Any

from layout import OTH

# Unit -> (column, row) in the Stacks scene (build.py places them below the VPC), and what it is for (deploy order comes from templates/stacks.json).
# pos None: the stack is built but not deployed yet; the page lists it in the table (with "tool") and does not draw it.
UNITS: dict[str, dict[str, Any]] = {
    "security": {
        "pos": (0, 0),
        "desc": "Data key, cluster secrets key and the alerts topic: every other stack encrypts with these keys or alerts to this topic.",
    },
    "network": {
        "pos": (1, 0),
        "desc": "VPC, two public and two private subnets, routes, S3 gateway endpoint and the security groups; prod also gets one NAT gateway per zone and flow logs.",
    },
    "registry": {
        "pos": (2, 0),
        "desc": "The single ECR repository of the image, pull-only for the node role and the deployment role.",
    },
    "database": {
        "pos": (3, 0),
        "desc": "PostgreSQL instance, RDS Proxy, the application and cursor secrets and the policy of the master secret.",
    },
    "cluster": {
        "pos": (4, 0),
        "desc": "EKS cluster (private endpoint, API authentication mode), node group, managed add-ons and the Pod Identity roles and associations.",
    },
    "storage": {
        "pos": (5, 0),
        "desc": "Ingestion bucket, queue and dead-letter queue, load balancer log bucket and the ingest pod identity.",
    },
    "scheduler": {
        "pos": (0, 1),
        "desc": "dev only (NatSchedulerEnabled): the function and schedules that create the NAT gateway at 08:00 and delete it at 22:00 Panama time.",
    },
    "rotation": {
        "pos": (1, 1),
        "desc": "The function that rotates the application secret every 3 days, and the rotation schedules.",
    },
    "deploy": {
        "pos": (2, 1),
        "desc": "The CodeBuild project that runs the addons, register, status and unregister commands inside the VPC, its role, and the cluster admin access entry.",
    },
    "bastion": {
        "pos": (3, 1),
        "desc": "dev only (EnableBastion): the Session Manager bastion, its read-only access entry and the session logs.",
    },
    "argocd": {
        "pos": (4, 1),
        "desc": "The EKS capability for Argo CD (managed, outside the VPC) and its role, and the rule that sends failed-sync and degraded-health notices to the alerts topic, with its dead-letter queue and alarm. Deleted first by the destroy, after the unregister builds.",
    },
    "alarms": {
        "pos": (5, 1),
        "desc": "17 alarms, the AWS Health rule and the weekly reminder. Deployed last (job finish), after Argo CD has synced the release, because it finds the load balancer and target groups by tag.",
    },
}

# Stacks of other repositories shown in the Stacks scene (grey zone). Not part of the table.
OTHER: dict[str, dict[str, Any]] = {
    "s_sam": {
        "slot": OTH(500),
        "title": "SAM stack",
        "sub": "SAM CLI",
        "detail": "Created by the SAM CLI, not by this repository. Its bucket holds the packaged functions and the deployment source archive.",
    },
    "s_shared": {
        "slot": OTH(580),
        "title": "Other repos",
        "sub": "edge, web page",
        "detail": "Shared edge (other repository): owns the API host name, the certificate (read here from /oecalc/<env>/api-certificate-arn) and the weighted Route 53 records; reads /oecalc/<env>/api-backends/eks/*.\nWeb page (other repository): owns the web page and the Cognito user pool whose pool id and app client id this repository receives as GitHub variables.",
    },
}

# Steps of the Stacks scene, in deploy order. Each step lists the units it lights; the text says why.
STEPS: list[dict[str, Any]] = [
    {
        "units": ["security", "network", "registry"],
        "title": "Foundation: keys, network, registry",
        "text": "security comes first because every other stack encrypts with its keys; network and registry need only the data key.",
    },
    {
        "units": ["scheduler"],
        "title": "scheduler (dev only)",
        "text": "Skipped in prod. In dev the NAT gateway is not owned by CloudFormation: this function creates and deletes it on a schedule.",
    },
    {
        "units": ["database", "rotation"],
        "title": "database, then rotation",
        "text": "The database stack exports the endpoints and the secret ARNs; rotation attaches its function to the application secret and to the master secret.",
    },
    {
        "units": ["cluster"],
        "title": "cluster",
        "text": "The cluster needs the private subnets, both keys and the secret ARNs for the pod roles. It is the stack that defines who may act inside Kubernetes on the AWS side.",
    },
    {
        "units": ["deploy", "bastion"],
        "title": "deploy and bastion",
        "text": "Both need the cluster: they add their access entry and the 443 rule to the cluster security group. bastion is deployed only in dev.",
    },
    {
        "units": ["storage"],
        "title": "storage",
        "text": "The ingestion bucket and queues, plus the ingest Pod Identity association, which needs the cluster name.",
    },
    {
        "units": ["argocd"],
        "title": "argocd",
        "text": "The Argo CD capability needs the cluster, and the data key and the alerts topic of security. Its change set guard has no replacement exception: a change of a create-only property stops the deployment.",
    },
    {
        "units": ["alarms"],
        "title": "alarms, last",
        "text": "Between argocd and alarms the pipeline installs the Cluster Autoscaler, pushes the image, registers the environment with Argo CD, records the release and waits for the sync; none of that is a stack. alarms comes after, because its dimensions (node group, load balancer, target groups) are found by tag once the controller has created them.",
    },
    {
        "units": "all",
        "title": "The whole set",
        "text": "Twelve stacks per environment (ten in prod, where scheduler and bastion are skipped), named stk-useast2-oecalc-eks-<unit>-<env>. List one with aws cloudformation list-stack-resources --stack-name <name>; the table below lists every resource from the templates.",
    },
]

# Every resource of every template: (plain purpose, node id where the page shows it or "" when it is not drawn).
# A row may also say {"zone": <zone id>} instead of a node.
RESOURCES: dict[str, dict[str, tuple[str, str]]] = {
    "security": {
        "DataKey": (
            "Customer managed key for RDS, S3, SQS, logs, SNS, ECR, secrets and node volumes; granted by alias in IAM.",
            "",
        ),
        "DataKeyAlias": ("Alias of the data key; IAM policies name the alias, never the key.", ""),
        "SecretsKey": ("Customer managed key for the envelope encryption of Kubernetes Secrets.", ""),
        "SecretsKeyAlias": ("Alias of the cluster secrets key.", ""),
        "AlertsTopic": (
            "Alerts topic: alarms, application errors, rejected files, AWS Health notices and the weekly reminder.",
            "i_sns",
        ),
        "AlertsTopicPolicy": ("Topic policy: TLS only and the services that may publish.", "i_sns"),
        "AlertsEmailSubscription": ("Email subscription of the owner; must be confirmed once.", "i_sns"),
    },
    "network": {
        "Vpc": ("The VPC of the environment.", "zone:vpc"),
        "PublicSubnetA": ("Public subnet, zone a: load balancer nodes and the NAT gateway.", "zone:vpc"),
        "PublicSubnetB": ("Public subnet, zone b: load balancer nodes.", "zone:vpc"),
        "PrivateSubnetA": (
            "Private subnet, zone a: nodes, database, proxy, CodeBuild, bastion, rotation function.",
            "zone:vpc",
        ),
        "PrivateSubnetB": ("Private subnet, zone b: same roles as zone a.", "zone:vpc"),
        "InternetGateway": ("Internet gateway of the public subnets.", "zone:vpc"),
        "InternetGatewayAttachment": ("Attaches the internet gateway to the VPC.", "zone:vpc"),
        "PublicRouteTable": ("Route table of the public subnets.", "zone:vpc"),
        "PublicInternetRoute": ("Default route of the public subnets to the internet gateway.", "zone:vpc"),
        "PublicSubnetARouteTableAssociation": ("Associates public subnet a with the public table.", "zone:vpc"),
        "PublicSubnetBRouteTableAssociation": ("Associates public subnet b with the public table.", "zone:vpc"),
        "PrivateRouteTable": (
            "Private route table (zone a; in dev also zone b); in dev its default route is owned by the scheduler.",
            "zone:vpc",
        ),
        "PrivateRouteTableB": ("Private route table of zone b (prod only).", "zone:vpc"),
        "PrivateSubnetARouteTableAssociation": ("Associates private subnet a with its table.", "zone:vpc"),
        "PrivateSubnetBRouteTableAssociation": ("Associates private subnet b with its table.", "zone:vpc"),
        "S3Endpoint": ("Gateway endpoint: S3 traffic stays off the NAT gateway.", ""),
        "NatEip": ("Elastic IP of the NAT gateway (kept allocated in dev while the gateway is deleted at night).", ""),
        "NatEipB": ("Elastic IP of the second NAT gateway (prod only).", ""),
        "NatGatewayA": ("NAT gateway of zone a (prod only; in dev the scheduler creates it).", ""),
        "NatGatewayB": ("NAT gateway of zone b (prod only).", ""),
        "PrivateDefaultRouteA": ("Default route of the private table of zone a to its NAT gateway (prod only).", ""),
        "PrivateDefaultRouteB": ("Default route of the private table of zone b (prod only).", ""),
        "AlbSecurityGroup": (
            "Load balancer: 443 and 80 from the internet, egress to the pods and to the token keys.",
            "r_alb",
        ),
        "NodeSecurityGroup": (
            "Nodes and pods: pod port from the load balancer, egress 443, DNS and the database path.",
            "",
        ),
        "DatabaseSecurityGroup": ("Database: 5432 only from the proxy, the nodes and the rotation function.", "r_db"),
        "ProxySecurityGroup": ("RDS Proxy: 5432 from the nodes, egress to the database only.", "r_proxy"),
        "CodeBuildSecurityGroup": (
            "Deployment build: no ingress, egress 443; admitted by the cluster security group.",
            "p_cb",
        ),
        "BastionSecurityGroup": ("Bastion: no ingress at all (Session Manager only), egress 443.", "o_bas"),
        "RotationSecurityGroup": ("Rotation function: no ingress, egress 443 and the database.", ""),
        "AlbToNodeEgress": ("Load balancer to the pods on the pod port.", "r_alb"),
        "NodeFromAlbIngress": ("Pod port from the load balancer.", "r_alb"),
        "NodeDnsUdpIngress": ("DNS over UDP between nodes.", ""),
        "NodeDnsTcpIngress": ("DNS over TCP between nodes.", ""),
        "NodeDnsUdpEgress": ("DNS over UDP between nodes.", ""),
        "NodeDnsTcpEgress": ("DNS over TCP between nodes.", ""),
        "NodeToProxyEgress": ("Pods to the database proxy.", "r_proxy"),
        "ProxyFromNodeIngress": ("Proxy admits 5432 from the nodes.", "r_proxy"),
        "NodeToDatabaseEgress": ("Migration job to the database instance.", "d_db"),
        "DatabaseFromNodeIngress": ("Database admits 5432 from the nodes (migration job).", "d_db"),
        "ProxyToDatabaseEgress": ("Proxy to the database.", "r_db"),
        "DatabaseFromProxyIngress": ("Database admits 5432 from the proxy.", "r_db"),
        "RotationToDatabaseEgress": ("Rotation function to the database.", ""),
        "DatabaseFromRotationIngress": ("Database admits 5432 from the rotation function.", ""),
        "FlowLogGroup": ("Log group of the VPC flow log (prod only).", ""),
        "FlowLogRole": ("Role that lets the flow log write to its group (prod only).", ""),
        "FlowLogRolePolicy": ("Permissions of the flow log role (prod only).", ""),
        "FlowLog": ("VPC flow log (prod only).", ""),
    },
    "registry": {
        "Repository": (
            "The one image repository: scan on push, immutable tags, last 10 kept, pull-only policy.",
            "d_ecr",
        ),
    },
    "scheduler": {
        "FunctionLogGroup": ("Log group of the NAT scheduler function.", ""),
        "KeepNatParameter": ("true skips the nightly shutdown (workflow Keep NAT); default false.", ""),
        "FunctionRole": ("Role of the NAT scheduler function.", ""),
        "FunctionRolePolicy": ("EC2 actions limited to this NAT gateway and this route table.", ""),
        "NatSchedulerFunction": ("Creates and deletes the NAT gateway and the private default route.", ""),
        "SchedulerRole": ("Role the schedules use to invoke the function.", ""),
        "SchedulerRolePolicy": ("Permission to invoke the function.", ""),
        "DownSchedule": ("Deletes the NAT gateway at 22:00 Panama time.", ""),
        "UpSchedule": ("Creates the NAT gateway at 08:00 Panama time.", ""),
        "ErrorsAlarm": ("A failed scheduler run emails the owner.", ""),
    },
    "database": {
        "SubnetGroup": ("Subnet group: the two private subnets.", "r_db"),
        "ParameterGroup": ("Parameter group with rds.force_ssl=1.", "r_db"),
        "PostgresqlLogGroup": ("Engine log group (exports on in prod).", ""),
        "UpgradeLogGroup": ("Upgrade log group (exports on in prod).", ""),
        "DbInstanceProd": (
            "The instance in prod: Multi-AZ, deletion protection, 15 days of backups (only one of the two definitions exists).",
            "r_db",
        ),
        "DbInstanceDev": ("The instance in dev: Single-AZ, 1 day of backups; master secret managed by RDS.", "r_db"),
        "AppSecret": ("Secret of the limited user calc_app, read by the pods and the proxy.", "r_sec"),
        "AppSecretPolicy": ("TLS-only policy of the application secret.", "r_sec"),
        "CursorSecret": ("Key that signs the history paging cursors; read only by the history pod.", "r_hist"),
        "CursorSecretPolicy": ("TLS-only policy of the cursor key secret.", "r_hist"),
        "MasterSecretPolicy": ("Policy of the master secret managed by RDS: denies access without TLS.", "q_msec"),
        "ProxyRole": ("Role the proxy uses to read the application secret.", "r_proxy"),
        "ProxyRolePolicy": ("Read the application secret, decrypt through Secrets Manager only.", "r_proxy"),
        "ProxyLogGroup": ("Log group of the proxy.", "r_proxy"),
        "Proxy": ("RDS Proxy: TLS required, pooled connections, no IAM database authentication.", "r_proxy"),
        "ProxyTargetGroup": ("Points the proxy to the instance.", "r_proxy"),
    },
    "rotation": {
        "FunctionLogGroup": ("Log group of the rotation function.", ""),
        "FunctionRole": ("Role of the rotation function.", ""),
        "FunctionRolePolicy": (
            "Rotate the application secret, read the master secret, network interfaces in the VPC.",
            "",
        ),
        "RotationFunction": ("Alternating-user rotation of the application secret, in the private subnets.", ""),
        "SecretsManagerPermission": ("Only Secrets Manager may invoke the function.", ""),
        "AppSecretRotation": ("Rotates the application secret every 3 days in an 8 hour window.", ""),
        "MasterSecretRotation": ("Rotation schedule of the master secret, managed by RDS.", ""),
        "ErrorsAlarm": ("A failed rotation emails the owner.", ""),
    },
    "cluster": {
        "ClusterRole": ("Role of the EKS control plane.", "d_api"),
        "ClusterRoleSecretsKeyPolicy": ("Lets the control plane use the cluster secrets key.", "d_api"),
        "NodeRole": ("Role of the nodes: worker node, CNI and ECR read-only policies.", ""),
        "ClusterLogGroup": ("Control plane logs (api, audit, authenticator, controllerManager, scheduler).", "d_api"),
        "Cluster": (
            "EKS cluster: private endpoint only, authentication mode API, no creator admin, secrets encryption.",
            "g_api",
        ),
        "VpcCniAddon": ("Managed add-on vpc-cni with network policies enabled.", "g_addons"),
        "KubeProxyAddon": ("Managed add-on kube-proxy.", "g_addons"),
        "PodIdentityAgentAddon": ("Managed add-on eks-pod-identity-agent: credentials for the pods.", "q_agent"),
        "NodeLaunchTemplate": ("Node launch template: IMDSv2 with hop limit 1, encrypted gp3 volume, no key pair.", ""),
        "NodeGroup": ("Managed node group t4g.medium arm64, 2 to 4 nodes, with the autoscaler tags.", ""),
        "CoreDnsAddon": ("Managed add-on coredns.", "g_addons"),
        "MetricsServerAddon": ("Managed add-on metrics-server: CPU metrics for the autoscalers.", "g_addons"),
        "LbcRole": ("Role of the AWS Load Balancer Controller.", "p_lbc"),
        "LbcRolePolicy": ("Load balancer permissions with tag conditions.", "p_lbc"),
        "LbcAssociation": (
            "Pod Identity: aws-load-balancer-controller/aws-load-balancer-controller to its role.",
            "p_lbc",
        ),
        "AutoscalerRole": ("Role of the Cluster Autoscaler.", "p_lbc"),
        "AutoscalerReadPolicy": ("Read the Auto Scaling groups and instance types.", "p_lbc"),
        "AutoscalerWritePolicy": ("Change the size of this node group only (tag condition).", "p_lbc"),
        "AutoscalerAssociation": ("Pod Identity: kube-system/cluster-autoscaler to its role.", "p_lbc"),
        "CalcRole": ("Role of add, sub, mul and div: application secret and alerts topic.", "q_role"),
        "CalcRolePolicy": ("Permissions of the calc role.", "q_role"),
        "CalcAssociation": ("Pod Identity: calculator/calc to the calc role.", "q_pia"),
        "HistoryRole": ("Role of history: application secret, cursor key and alerts topic.", "r_hist"),
        "HistoryRolePolicy": ("Permissions of the history role.", "r_hist"),
        "HistoryAssociation": ("Pod Identity: calculator/history to the history role.", "r_hist"),
        "MigrateRole": ("Role of the migration Job: master and application secrets.", "d_job"),
        "MigrateRolePolicy": ("Permissions of the migrate role.", "d_job"),
        "MigrateAssociation": ("Pod Identity: calculator/migrate to the migrate role.", "d_job"),
    },
    "deploy": {
        "BuildLogGroup": ("Log group of the deployment builds.", "d_cb"),
        "DeployRole": ("Service role of the build; only this project can assume it.", "p_cb"),
        "DeployProject": ("CodeBuild project in the private subnets with the fixed buildspec.", "d_cb"),
        "DeployAccessEntry": ("Access entry of the build role: AmazonEKSClusterAdminPolicy.", "p_ae"),
        "ClusterFromBuildIngress": ("443 from the build to the cluster security group.", "p_api"),
    },
    "bastion": {
        "SessionLogGroup": ("Encrypted log group of the sessions.", "o_logs"),
        "SessionDocument": ("Session preferences: logging, idle 20 minutes, maximum 60 minutes.", "o_ssm"),
        "BastionRole": ("Role of the bastion: Session Manager, describe the cluster, write session logs.", "o_bas"),
        "BastionInstanceProfile": ("Instance profile of the bastion role.", "o_bas"),
        "BastionInstance": ("The bastion: private subnet, no public IP, no key pair.", "o_bas"),
        "BastionAccessEntry": ("Access entry of the bastion role: view policy and the read-only group.", "o_ae"),
        "ClusterFromBastionIngress": ("443 from the bastion to the cluster security group.", "o_api"),
    },
    "storage": {
        "DeadLetterQueue": ("Dead-letter queue of the ingestion queue.", "i_dlq"),
        "IngestQueue": ("Queue of the S3 events of incoming/*.csv.", "i_sqs"),
        "IngestQueuePolicy": ("TLS only; only the ingestion bucket may send events.", "i_sqs"),
        "DeadLetterQueuePolicy": ("TLS-only policy of the dead-letter queue.", "i_dlq"),
        "IngestBucket": ("Ingestion bucket with the prefixes incoming, processed, rejected and reports.", "i_inc"),
        "IngestBucketPolicy": ("TLS only, TLS 1.2 minimum.", "i_inc"),
        "AlbLogBucket": ("Access logs of the load balancer.", "r_alb"),
        "AlbLogBucketPolicy": ("Lets the load balancer log delivery write; TLS only.", "r_alb"),
        "IngestRole": ("Role of the ingestion worker: queue, the four prefixes, application secret, alerts.", "i_ing"),
        "IngestRolePolicy": ("Permissions of the ingest role.", "i_ing"),
        "IngestAssociation": ("Pod Identity: calculator/ingest to the ingest role.", "i_ing"),
    },
    "argocd": {
        "CapabilityRole": (
            "Role of the Argo CD capability: read-only use of the GitHub connection for this repository and the configuration repository, and PutEvents on the default bus under one source.",
            "",
        ),
        "ArgoCdCapability": (
            "Managed Argo CD (EKS capability, namespace argocd) with IAM Identity Center sign-in; only the owner is mapped, to ADMIN.",
            "",
        ),
        "SyncEventsDeadLetterQueue": ("Dead-letter queue of the failed-sync rule, encrypted with the data key.", ""),
        "SyncEventsDeadLetterQueuePolicy": ("Only the failed-sync rule may send to it; TLS only.", ""),
        "SyncRule": ("Failed syncs and degraded health of the Argo CD applications to the alerts topic.", ""),
        "SyncEventsDeadLetterAlarm": ("A failed-sync notice reached the dead-letter queue.", ""),
    },
    "alarms": {
        "NodesInServiceAlarm": ("Fewer nodes in service than the minimum.", ""),
        "HealthyHostsAddAlarm": ("No healthy add target.", ""),
        "HealthyHostsSubAlarm": ("No healthy sub target.", ""),
        "HealthyHostsMulAlarm": ("No healthy mul target.", ""),
        "HealthyHostsDivAlarm": ("No healthy div target.", ""),
        "HealthyHostsHistoryAlarm": ("No healthy history target.", ""),
        "LoadBalancer5xxAlarm": ("5XX produced by the load balancer.", ""),
        "Target5xxAlarm": ("5XX produced by the pods.", ""),
        "RdsFreeStorageAlarm": ("Low free storage on the database.", ""),
        "RdsConnectionsAlarm": ("Too many database connections.", ""),
        "RdsCpuAlarm": ("High database CPU.", ""),
        "RdsFreeableMemoryAlarm": ("Low database memory.", ""),
        "ProxyAuthFailuresAlarm": ("Authentication failures at the proxy.", ""),
        "ProxyDatabaseFailuresAlarm": ("Proxy cannot reach the database.", ""),
        "DeadLetterQueueAlarm": ("A message reached the ingestion dead-letter queue.", "i_alarm"),
        "IngestQueueAgeAlarm": ("The oldest ingestion message waits too long.", "i_alarm"),
        "BuildFailuresAlarm": ("A deployment build failed.", ""),
        "HealthEventsDeadLetterQueue": ("Dead-letter queue of the health events rule.", ""),
        "HealthEventsDeadLetterQueuePolicy": ("Lets EventBridge write to that queue.", ""),
        "HealthRule": ("AWS Health events of EKS to the alerts topic.", ""),
        "ReminderRole": ("Role of the weekly reminder schedule.", ""),
        "ReminderRolePolicy": ("Publish to the alerts topic.", ""),
        "ReminderSchedule": ("Weekly reminder: cluster name, version and end of standard support.", ""),
    },
}
