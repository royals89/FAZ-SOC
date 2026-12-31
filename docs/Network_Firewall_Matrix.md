# Network and Firewall Matrix

> **Status: NOT APPLIED.** No security group, endpoint, host or container described here exists. The Terraform has only been validated and tested offline with a mocked provider. `docker-compose.yml` has not been run with a Docker daemon (stated in the header of the file).
> No IP address, CIDR or FortiAnalyzer port is known. Where the code has no default, this document writes `<set in terraform.tfvars>`.

Status words: **NOT APPLIED** (defined, never created), **UNVERIFIED** (depends on something not available), **NOT IMPLEMENTED** (not in the code).

Source of truth:

- `infrastructure/terraform/modules/network/main.tf` (host and endpoint security groups)
- `infrastructure/terraform/modules/rds/main.tf:13-37`, `modules/opensearch/main.tf:27-51`, `modules/ai-runtime/main.tf:93-157`, `modules/vpc-endpoints/main.tf`
- `infrastructure/terraform/environments/prod/variables.tf`
- `docker-compose.yml`, `deployment/docker/daemon.json`
- `reverse-proxy/nginx.conf`, `reverse-proxy/api_proxy.inc`
- `collector/soc_collector/config.py`, `collector/soc_collector/receiver.py`

---

## 1. Inputs with no default

These values decide the firewall rules. None is in the code.

| Input | Variable / setting | Default in code | Where it is used |
|---|---|---|---|
| FortiAnalyzer source CIDRs | `faz_source_cidrs` (`variables.tf:70`) | **none** — `<set in terraform.tfvars>` | Host security group ingress |
| The same list for the collector | `SOC_FAZ_SOURCES` (in `/opt/soc/.env`, template `deployment/compose/soc.env.example`) | **none** — required (`config.py:60`) | Collector allow-list |
| Collector TCP port | `collector_port` (`variables.tf:83`) | **none** — `<set in terraform.tfvars>`, 1024-65535 | Security group, published port, listener |
| UI client CIDRs | `ui_client_cidrs` (`variables.tf:92`) | `[]` — no rule, nobody can reach the UI | Host security group ingress |
| Interface endpoint list | `interface_endpoint_services` (`variables.tf:211`) | `[]` — no endpoints created | `modules/vpc-endpoints` |
| S3 gateway route tables | `s3_gateway_route_table_ids` (`variables.tf:223`) | `[]` — no gateway endpoint created | `modules/vpc-endpoints` |
| Endpoint private DNS | `endpoint_private_dns_enabled` (`variables.tf:217`) | `false` | `modules/vpc-endpoints` |
| VPC and subnets | `vpc_id`, `existing_private_subnet_ids` / `new_private_subnets` | **none** / empty | All security groups |
| Host private IP for the UI | `SOC_UI_BIND_IP` (in `/opt/soc/.env`) | **none** — compose refuses to start without it (service `reverse-proxy` in `docker-compose.yml`) | Reverse proxy published port |
| Identity provider address | `SOC_OIDC_ISSUER` | **none** | Backend outbound |

Two lists must be kept the same by hand: `faz_source_cidrs` (Terraform) and `SOC_FAZ_SOURCES` (collector). The host bootstrap writes only `SOC_COLLECTOR_PORT` to `/etc/soc/host.env`. It does not write `SOC_FAZ_SOURCES`. Compose reads its settings from `/opt/soc/.env`, which the operator fills in from the template.

Rules the code enforces on these inputs:

| Input | Terraform rule | Collector rule |
|---|---|---|
| FortiAnalyzer source | Valid CIDR, no wider than /24. `0.0.0.0/0` is rejected. | Any prefix except length 0 (`config.py:38-40`). It is looser than Terraform. |
| Collector port | 1024-65535 | Required, no range check |
| UI client CIDRs | Must not contain `0.0.0.0/0`. Other wide ranges are not rejected. | n/a |

---

## 2. Flow matrix: into the host

| # | Source | Destination | Protocol / port | Purpose | Enforced by |
|---|---|---|---|---|---|
| 1 | Each FortiAnalyzer, `<set in terraform.tfvars>` | Host private IP | TCP `<set in terraform.tfvars>` | Log forwarding to the collector | (a) Security group `soc-prod-host`, one ingress rule per entry in `faz_source_cidrs` (`modules/network/main.tf:65-75`). (b) Published port `${SOC_COLLECTOR_PORT}:${SOC_COLLECTOR_PORT}/tcp` on all host addresses (service `collector` in `docker-compose.yml`). (c) Collector allow-list: a connection from an unregistered address is closed (`receiver.py:68-78,151-155`). |
| 2 | UI clients, `ui_client_cidrs` (default: none) | Host private IP `SOC_UI_BIND_IP` | TCP 443 | Web interface and API | (a) Security group `soc-prod-host`, one ingress rule per CIDR (`modules/network/main.tf:77-86`). (b) Published port `<SOC_UI_BIND_IP>:443 -> 8443` (service `reverse-proxy` in `docker-compose.yml`). (c) nginx: TLS 1.2 / 1.3 only (`nginx.conf:17-24`). |

There are no other ingress rules on the host security group. In particular:

- No SSH (22) rule. Administration is expected through Systems Manager, which needs outbound access only.
- No rule for the container health ports (9101-9107) or for the API (8000) and frontend (8080). These are not published by compose either.

Notes on flow 1:

- **Transport.** The collector refuses to start without TLS unless `SOC_ALLOW_PLAINTEXT=true` is set (`receiver.py:80-88`). With TLS: minimum TLS 1.2; client certificates are required only when `SOC_TLS_CLIENT_CA` is set. Which mode FortiAnalyzer 7.6.9 will use, and the framing it sends, is UNVERIFIED. Framing defaults to `auto`.
- **Only TCP.** There is no UDP listener and no UDP security group rule. UDP syslog is NOT IMPLEMENTED.
- **Source address seen by the collector.** The allow-list checks the peer address of the TCP connection. It works only if Docker passes the real source address to the container. With `userland-proxy: false` (`deployment/docker/daemon.json`) this is expected, but UNVERIFIED. Any NAT between FortiAnalyzer and the host changes the address that must be registered.
- **Connection limit.** 64 concurrent connections by default (`config.py:63`).

Notes on flow 2 (nginx, `reverse-proxy/nginx.conf`):

| Control | Value |
|---|---|
| Listener | 8443 inside the container, TLS, HTTP/2. No port 80 listener, no redirect. |
| Certificate | `/etc/soc/tls/tls.crt`, `tls.key`, mounted from the host. The source is an open decision. |
| Routing | `/api/` to `backend:8000`. `/api/v1/stream` to `backend:8000` unbuffered, at most 6 connections per client address. Everything else to `frontend:8080`, `GET` and `HEAD` only. `/api/docs` and `/api/openapi.json` return 404. |
| Rate limit | 20 requests per second per client address on `/api/`, burst 60, then 429 |
| Request size | 1 MB body |
| Client address | `X-Forwarded-For` is set to the real peer address, not appended (`api_proxy.inc:7`). The backend trusts one hop. |

The collector TLS files and the reverse proxy TLS files share one host directory, `/etc/soc/tls` (services `collector` and `reverse-proxy` in `docker-compose.yml`).

---

## 3. Flow matrix: out of the host

The host security group has **no `0.0.0.0/0` egress**. These are all of its egress rules.

| # | Source | Destination | Protocol / port | Purpose | Enforced by |
|---|---|---|---|---|---|
| 3 | Host SG | VPC CIDR (read from the existing VPC) | TCP 443 | Interface VPC endpoints and other HTTPS inside the VPC | `modules/network/main.tf:90-97` |
| 4 | Host SG | S3 prefix list `com.amazonaws.ap-south-1.s3` | TCP 443 | S3 through a gateway endpoint | `modules/network/main.tf:99-106` |
| 5 | Host SG | VPC CIDR | UDP 53 | DNS to the VPC resolver | `modules/network/main.tf:108-115` |
| 6 | Host SG | VPC CIDR | TCP 53 | DNS to the VPC resolver | `modules/network/main.tf:117-124` |
| 7 | Host SG | SG `soc-prod-db` | TCP 5432 | PostgreSQL | `modules/rds/main.tf:30-37` (egress) and `:20-27` (ingress on the database SG) |
| 8 | Host SG | SG `soc-prod-opensearch` | TCP 443 | OpenSearch HTTPS | `modules/opensearch/main.tf:44-51` (egress) and `:34-41` (ingress on the domain SG) |
| 9 | Host SG | SG `soc-prod-vpce` | TCP 443 | Interface endpoints created by this project | Ingress on the endpoint SG, `modules/network/main.tf:134-141`. Egress is covered by flow 3. |

Flow 3 is wide: it allows HTTPS from the host to **every** address in the VPC, not only to SOC resources.

### 3.1 Host to RDS (flow 7)

| Item | Value |
|---|---|
| Port | 5432 |
| Encryption | Required by the server (`rds.force_ssl = 1`). Clients use `sslmode=verify-full` with the RDS certificate bundle. |
| Authentication | IAM token, one database role per container. See `docs/IAM_Permissions.md`. |
| Who connects | `backend`, `db-migrate`, `detection-worker`, `opensearch-indexer`, `ai-worker`, `report-worker`, `health-worker` |
| Database SG ingress | From the host SG and from the agent SG only. No CIDR rule. Not publicly accessible. |

### 3.2 Host to OpenSearch (flow 8)

| Item | Value |
|---|---|
| Port | 443 |
| Encryption | HTTPS enforced, minimum TLS 1.2 |
| Authentication | SigV4-signed requests. Domain policy names five IAM roles. Fine-grained access control inside the domain. |
| Who connects | `backend`, `opensearch-indexer`, `opensearch-setup`, `report-worker` |
| Domain SG ingress | From the host SG and from the agent SG only |

### 3.3 Host to AWS service endpoints (flows 3, 4, 9)

The list below is derived from the IAM policies and from the AWS clients the code creates. It says which AWS APIs are called. **It is not a list of endpoints that will exist.** `interface_endpoint_services` defaults to empty, and which endpoints already exist in the VPC is UNVERIFIED until the read-only discovery has been run.

| AWS API | Called by | Evidence |
|---|---|---|
| STS | Host credential broker (`aws sts assume-role`) | `deployment/host/soc-credential-broker.sh:25` |
| ECR (API and image registry) | Host Docker daemon, image pull | `modules/iam/main.tf:35-49` |
| S3 | Host (image layers), `backend` (report download), `report-worker` (report files) | `environments/prod/main.tf:250-254,295-299` |
| Systems Manager (and its session/message channels) | Host SSM agent | `modules/iam/main.tf:29-32` (managed policy) |
| CloudWatch Logs | Host (permission exists; no code ships logs) | `modules/iam/main.tf:51-59` |
| Kinesis Data Streams | `kinesis-publisher`, `detection-worker`, `opensearch-indexer` | `main.tf:89-99,152-162` |
| CloudWatch (metrics) | `kinesis-publisher`, `detection-worker`, `opensearch-indexer`, `ai-worker`, `report-worker`, `health-worker` (write); `backend`, `report-worker` (read) | `main.tf` `PutMetricData` / `GetMetricData` statements |
| SNS | `detection-worker` | `main.tf:182-186` |
| SQS | `ai-worker`, `report-worker` | `main.tf:312-316,373-377` |
| Bedrock AgentCore (invoke) | `ai-worker` | `main.tf:390-394` |
| KMS | Not called directly. All KMS use is through `kms:ViaService` by the services above. | |
| RDS API | Not called over the network. The login token is signed locally (`backend/soc_backend/db.py:15`). | |

Only this text in the code names endpoint services: the variable description gives `kinesis-streams, sts, logs, monitoring` as examples (`modules/vpc-endpoints/variables.tf:19`). The exact endpoint service name for each API above must be confirmed for `ap-south-1`. UNVERIFIED.

How the containers find the endpoints when private DNS is off (the default):

| Setting | Read explicitly by the code in | Passed to the container by `docker-compose.yml`? |
|---|---|---|
| `SOC_KINESIS_ENDPOINT_URL` (also passed as `AWS_ENDPOINT_URL_KINESIS`) | publisher, detection worker, indexer | Yes, every AWS-calling service |
| `AWS_ENDPOINT_URL_CLOUDWATCH` | detection worker, indexer, report worker, health worker | Yes, every AWS-calling service |
| `AWS_ENDPOINT_URL_SNS` | detection worker | Yes, every AWS-calling service |
| `AWS_ENDPOINT_URL_SQS` | AI worker, report worker | Yes, every AWS-calling service |
| `AWS_ENDPOINT_URL_S3` | report worker | Yes, every AWS-calling service |
| `AWS_ENDPOINT_URL_BEDROCK_AGENTCORE` | none (read by the AWS SDK) | Yes, every AWS-calling service |

One shared block, `x-aws-endpoints` in `docker-compose.yml`, gives the same set of variables to every service that calls AWS: `kinesis-publisher`, `backend`, `db-migrate`, `detection-worker`, `opensearch-indexer`, `ai-worker`, `report-worker`, `health-worker` and `opensearch-setup`. The AWS SDK reads `AWS_ENDPOINT_URL_<SERVICE>` by itself, so a client created without an explicit endpoint (for example the CloudWatch client in `ai/soc_ai/worker.py` and the backend's clients) uses them too. The values come from `/opt/soc/.env` (template `deployment/compose/soc.env.example`) and are empty by default. NOT TESTED against real endpoints.

Passing the variables does not create a route. With `interface_endpoint_services = []` no endpoint exists to point them at, and with `endpoint_private_dns_enabled = false` an empty value makes the SDK use the public AWS host name, which is outside the VPC CIDR and blocked by the host security group. Either the interface endpoints are created and their URLs are set in `/opt/soc/.env`, or private DNS is turned on (a VPC-wide change that needs its own approval), or another route is approved. Open decision. The block has no variable for STS (used by the credential broker on the host), ECR, SSM, Athena or Bedrock model invocation.

### 3.4 Host outbound flows that have no security group rule

| Flow | Needed by | Status |
|---|---|---|
| Host to `download.docker.com` and the Ubuntu package archive, TCP 443 / 80 | Host bootstrap, Docker install (`deployment/cloud-init/host-bootstrap.sh.tftpl:57-73`) | No egress rule. The script says a proxy, NAT or internal mirror is needed. None is defined. NOT IMPLEMENTED. |
| `backend` to the OIDC identity provider, TCP 443 | Single sign-on (service `backend` in `docker-compose.yml`) | The address is not known. If the provider is outside the VPC CIDR, there is no egress rule and no route. UNVERIFIED. |
| Host to an NTP source | Time sync | No UDP 123 rule. The link-local Amazon Time Sync address does not pass through security groups; whether the AMI uses it is UNVERIFIED. |
| SNS to subscribers (email, HTTPS, SMS) | Alert delivery | Sent by AWS, not by the host. No host rule needed. Subscriptions default to none. |

---

## 4. Flow matrix: AgentCore runtime

The agent does not run on the host. In VPC mode its network interfaces are placed in the private subnets with the security group `soc-prod-ai-agent` (`modules/ai-runtime/main.tf:175-181`). The runtime is created only when `ai_runtime_image` is set. The security group and its rules are always created. The module is NOT TESTED against AWS.

| # | Source | Destination | Protocol / port | Purpose | Enforced by |
|---|---|---|---|---|---|
| 10 | `ai-worker` container (host SG) | Bedrock AgentCore API endpoint | TCP 443 | `InvokeAgentRuntime` | Host egress flow 3, if an endpoint exists in the VPC. UNVERIFIED. |
| 11 | Agent SG | SG `soc-prod-db` | TCP 5432 | Read incident context as `soc_ai_reader` | Egress `modules/ai-runtime/main.tf:101-108`; ingress on the database SG `:139-146` |
| 12 | Agent SG | SG `soc-prod-opensearch` | TCP 443 | Event search | Egress through flow 13; ingress on the domain SG `:148-157` |
| 13 | Agent SG | VPC CIDR | TCP 443 | Search domain and interface endpoints | `modules/ai-runtime/main.tf:110-117` |
| 14 | Agent SG | SG `soc-prod-vpce` | TCP 443 | Interface endpoints created by this project | Ingress on the endpoint SG `:148-157` |
| 15 | Agent SG | S3 prefix list | TCP 443 | Raw archive and Athena results | `modules/ai-runtime/main.tf:119-126` |
| 16 | Agent SG | VPC CIDR | UDP 53, TCP 53 | DNS | `modules/ai-runtime/main.tf:128-137` |

The agent security group has **no ingress rule**. The AI worker never connects to the agent directly. It calls the AgentCore API, and the service delivers the request to the container (HTTP, port 8080 inside the runtime, `ai/soc_ai/runtime_app.py:4`).

AWS APIs the agent calls, from its IAM policy (`environments/prod/main.tf:410-481`): Bedrock model invocation, Athena, Glue, S3, CloudWatch Logs, ECR (image pull, by the service). Each needs a private path from the subnets. None is created by default. UNVERIFIED (also stated in `docs/milestone-6/AI_Operations.md`).

If `ai_model_region` is set to another Region, the agent calls a Bedrock endpoint in that Region. No rule or route for that exists. UNVERIFIED.

---

## 5. Flows between AWS services (no security group)

These run inside AWS and are controlled by IAM and resource policies only.

| Source | Destination | Purpose | Controlled by |
|---|---|---|---|
| Firehose | Kinesis stream | Read events | Role `soc-prod-raw-archive-delivery` |
| Firehose | S3 raw archive bucket | Write archive objects | Same role; bucket policy (TLS only) |
| EventBridge Scheduler | SQS `soc-prod-report-ticks` | Report tick every 5 minutes | Role `soc-prod-report-scheduler` |
| CloudWatch alarms | SNS `soc-prod-operations` | Alarm notifications | Topic policy, `ops` key policy |
| OpenSearch, RDS, Firehose | CloudWatch Logs | Service logs | Log resource policy / service roles |
| Athena | S3 raw archive and results buckets | Archive queries for the agent | Agent role |
| S3 | Access-log bucket | Server access logs | Bucket policy |

---

## 6. Container-to-container flows

Source: `docker-compose.yml` (top-level `networks:` block) and each service's `networks:` list.

### 6.1 Networks

| Network | Internal (no route out)? | Members |
|---|---|---|
| `ingest` | No | `collector` |
| `edge` | No | `reverse-proxy` |
| `app` | **Yes** | `reverse-proxy`, `frontend`, `backend`, `health-worker` |
| `aws-egress` | No | `kinesis-publisher`, `backend`, `db-migrate`, `detection-worker`, `opensearch-indexer`, `opensearch-setup`, `ai-worker`, `report-worker`, `health-worker` |
| `data` | Yes | **No service uses it.** Declared but unused. |

### 6.2 Flows the code uses

| # | Source | Destination | Protocol / port | Purpose | Enforced by |
|---|---|---|---|---|---|
| 17 | `reverse-proxy` | `backend` | HTTP 8000 | API requests under `/api/` | Shared network `app`; `nginx.conf:53-70` |
| 18 | `reverse-proxy` | `frontend` | HTTP 8080 | Static files | Shared network `app`; `nginx.conf:72-79` |
| 19 | `health-worker` | `backend` | HTTP 8000, `/api/v1/health` | Availability probe | Shared networks `app` and `aws-egress`; `SOC_HEALTH_API_URL` of service `health-worker` in `docker-compose.yml` |
| 20 | `health-worker` | `frontend` | HTTP 8080, `/healthz` | Availability probe | Shared network `app`; `SOC_HEALTH_FRONTEND_URL` of service `health-worker` in `docker-compose.yml` |
| 21 | `collector` | `kinesis-publisher` | No network flow. Shared directory `/var/lib/soc/spool`. | Hand-over of received logs | Volume `spool`, group 2100 |
| 22 | Each container | Itself, `127.0.0.1` | HTTP 9101-9107, 8000, 8080, 8443 | Docker health check | Runs inside the container |

Traffic between containers is plain HTTP. TLS ends at the reverse proxy.

### 6.3 What the networks do and do not isolate

- `collector` is alone on `ingest`. `frontend` is only on the internal `app` network. `reverse-proxy` is on `edge` and `app` only. None of the three shares a network with the workers on `aws-egress`, except through `backend` and `health-worker`.
- `collector` and `reverse-proxy` have no AWS credentials. Their networks (`ingest`, `edge`) are **not** internal, so they are not blocked from the VPC by Docker. The comment "has no route to AWS APIs" (service `collector` in `docker-compose.yml`) is not enforced by the network definition. All containers leave the host through the same host security group.
- All nine members of `aws-egress` share one network. Compose does not stop them from connecting to each other. Each listens on a health port bound to `0.0.0.0` inside its container (`SOC_HEALTH_HOST: 0.0.0.0`): 9102 publisher, 9103 detection, 9104 indexer, 9105 AI worker, 9106 report worker, 9107 health worker. `backend` (8000) is also reachable from every member of `aws-egress`.
- `"icc": false` in `deployment/docker/daemon.json` applies to Docker's default bridge. Its effect on these user-defined networks is UNVERIFIED. Do not count on it.
- There is no host firewall (iptables / nftables rules) in the repository beyond what Docker creates. NOT IMPLEMENTED.

### 6.4 Published ports (complete list)

| Container | Host address : port | Container port | Reachable from |
|---|---|---|---|
| `collector` | all host addresses : `<SOC_COLLECTOR_PORT>` | same | FortiAnalyzer sources only (security group) |
| `reverse-proxy` | `<SOC_UI_BIND_IP>` : 443 | 8443 | `ui_client_cidrs` only (security group) |

No other container publishes a port.

---

## 7. Security groups: complete rule list

| Security group | Direction | Peer | Port | File |
|---|---|---|---|---|
| `soc-prod-host` | in | each `faz_source_cidrs` entry | TCP `collector_port` | `modules/network/main.tf:65` |
| | in | each `ui_client_cidrs` entry | TCP 443 | `modules/network/main.tf:77` |
| | out | VPC CIDR | TCP 443 | `modules/network/main.tf:90` |
| | out | S3 prefix list | TCP 443 | `modules/network/main.tf:99` |
| | out | VPC CIDR | UDP 53, TCP 53 | `modules/network/main.tf:108,117` |
| | out | SG `soc-prod-db` | TCP 5432 | `modules/rds/main.tf:30` |
| | out | SG `soc-prod-opensearch` | TCP 443 | `modules/opensearch/main.tf:44` |
| `soc-prod-vpce` | in | SG `soc-prod-host` | TCP 443 | `modules/network/main.tf:134` |
| | in | SG `soc-prod-ai-agent` | TCP 443 | `modules/ai-runtime/main.tf:148` |
| | out | none defined | | |
| `soc-prod-db` | in | SG `soc-prod-host` | TCP 5432 | `modules/rds/main.tf:20` |
| | in | SG `soc-prod-ai-agent` | TCP 5432 | `modules/ai-runtime/main.tf:139` |
| | out | none defined | | |
| `soc-prod-opensearch` | in | SG `soc-prod-host` | TCP 443 | `modules/opensearch/main.tf:34` |
| | in | SG `soc-prod-ai-agent` | TCP 443 | `modules/ai-runtime/main.tf:148` |
| | out | none defined | | |
| `soc-prod-ai-agent` | in | none | | |
| | out | SG `soc-prod-db` | TCP 5432 | `modules/ai-runtime/main.tf:101` |
| | out | VPC CIDR | TCP 443 | `modules/ai-runtime/main.tf:110` |
| | out | S3 prefix list | TCP 443 | `modules/ai-runtime/main.tf:119` |
| | out | VPC CIDR | UDP 53, TCP 53 | `modules/ai-runtime/main.tf:128` |

"None defined" for egress assumes the provider removes the default allow-all egress rule when a security group is created by Terraform. That is the documented behaviour of the AWS provider, but it is UNVERIFIED here because nothing has been applied. Check it in the first plan.

Not managed by this code: network ACLs, route tables, existing security groups on existing VPC endpoints, VPC flow logs. If an existing endpoint is reused, its security group must allow the host and agent security groups. UNVERIFIED.

---

## 8. On-premises and Direct Connect side

**To be confirmed by the network team (UNVERIFIED).** The repository contains no on-premises firewall rule, no route and no FortiAnalyzer configuration. Nothing below has been checked. The values in angle brackets are not known.

| # | What must be open or configured | From | To | Protocol / port | Why |
|---|---|---|---|---|---|
| A | Firewall rule on every on-premises firewall in the path | Each FortiAnalyzer forwarding source address `<set in terraform.tfvars>` | SOC host private IP (Terraform output `host_private_ip`, known only after apply) | TCP `<collector_port, set in terraform.tfvars>` | Log forwarding (flow 1) |
| B | Route from the FortiAnalyzer networks to the SOC subnet over Direct Connect | FortiAnalyzer networks | SOC private subnet CIDR `<not known>` | n/a | Reachability of flow 1 |
| C | Return route from the SOC subnet to the FortiAnalyzer networks | SOC private subnet (existing route table) | FortiAnalyzer networks | n/a | Return traffic. This code adds no routes. |
| D | No address translation between FortiAnalyzer and the host, or the translated address registered instead | | | | The security group and the collector both check the source address |
| E | Firewall rule for UI users | Corporate ranges `<ui_client_cidrs, set in terraform.tfvars>` | SOC host private IP | TCP 443 | Web interface (flow 2) |
| F | Route and return route between the corporate ranges and the SOC subnet | | | n/a | Reachability of flow 2 |
| G | DNS name for the web interface, and a certificate for that name | | | | `SOC_PUBLIC_BASE_URL` has no default. Certificate source is an open decision. |
| H | Path from the host to the OIDC identity provider | SOC host | Identity provider `<not known>` | TCP 443 | Single sign-on. Needs a route and an egress rule if the provider is outside the VPC. |
| I | Path for the host to install packages (proxy, mirror or NAT) | SOC host | Package sources | TCP 443 / 80 | Host bootstrap. Not provided by this code. |
| J | Network ACLs on the SOC subnets allow the flows above and their return traffic | | | | NACLs are not managed here |
| K | Which FortiAnalyzer address is the forwarding source (management or another interface), and whether forwarding uses TCP with or without TLS | | | | Decides rows A and D and the collector TLS setting. A FortiAnalyzer 7.6.9 fact to confirm with the FortiAnalyzer owner. |
| L | Whether traffic over Direct Connect is encrypted | | | | Direct Connect is not encrypted by default (`config.py:72`). If the collector runs without TLS, logs cross the link in clear text. |

Nothing needs to be opened **from** AWS **to** FortiAnalyzer. The code never connects to FortiAnalyzer: there is no API client, no polling and no outbound rule towards the FortiAnalyzer networks.

---

## 9. Open items found while writing this matrix

1. No default path to AWS APIs: endpoint list empty, private DNS off, no NAT, no `0.0.0.0/0` egress (section 3.3).
2. Host bootstrap needs internet package sources that the security group does not allow (section 3.4).
3. Identity provider reachability is not covered by any rule (section 3.4).
4. `faz_source_cidrs` and `SOC_FAZ_SOURCES` are two separate lists with different validation (section 1).
5. Host egress on 443 covers the whole VPC CIDR (flow 3).
6. `ingest` and `edge` networks are not internal; the unused `data` network is (section 6.3).
7. Collector port is published on all host addresses; the UI port only on `SOC_UI_BIND_IP` (section 6.4).
