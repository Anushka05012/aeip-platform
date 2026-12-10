# Integrations: getting data from the tools a project already uses

During an incident, an engineer jumps between the repository, CI, the deploy dashboard, the error tracker,
the alerting tool, logs, feature flags and tickets. AEIP pulls all of these onto one timeline, so the incident
engine can line up "what changed" with "what broke".

The **Integrations** page (sidebar → Integrations) does three things for the active repository:

1. **Detects** the tools the repository uses from its own files (for example `vercel.json`, a `Jenkinsfile`,
   `@sentry/nextjs` in `package.json`, `pagerduty_configs` in `alertmanager.yml`, Terraform files, Jira keys in
   commit messages). Only file names and up to 40 small manifest files are read, and nothing is executed.
2. **Shows** which of those tools already send data: the number of events received and the latest one.
3. **Connects** the others, in whichever way the tool supports:
   - **Pull**: AEIP calls the tool's API. This works from a laptop with no public URL, and the first pull
     back-fills the last 7 days.
   - **Webhook**: the tool calls AEIP when something happens. Data arrives in real time, but AEIP has to be
     reachable from the tool.
   - **Logs**: send log text to AEIP (databases, or any app without an error tracker).

## Supported tools

| Area | Tool | Pull | Webhook (`/api/events/<format>`) | How AEIP detects it |
|---|---|---|---|---|
| CI/CD | GitHub Actions | built in | built in | `.github/workflows/*` |
| | GitLab CI/CD | ✓ | `gitlab` (pipeline, deployment, push) | `.gitlab-ci.yml` |
| | Jenkins | ✓ | `jenkins` (Notification plugin) | `Jenkinsfile` |
| | CircleCI | ✓ | `circleci` | `.circleci/config.yml` |
| | Azure Pipelines | | `azure-devops` | `azure-pipelines.yml` |
| Deploys & hosting | GitHub Deployments | | `github` | `environment:` in workflows |
| | Vercel | ✓ | `vercel` | `vercel.json` |
| | Netlify | ✓ | `netlify` | `netlify.toml` |
| | Render | ✓ | `render` | `render.yaml` |
| | Heroku | ✓ | `heroku` | root `Procfile`, Heroku `app.json` |
| | Kubernetes | | `kubernetes` (Event objects) | Deployment manifests, Helm, Kustomize |
| | Argo CD | | `argocd` (template below) | `argoproj.io` manifests |
| Infrastructure & flags | Terraform Cloud | | `terraform` | `*.tf` |
| | LaunchDarkly | ✓ | `launchdarkly` | SDK in dependencies |
| | Unleash | | `unleash` | SDK in dependencies |
| Errors | Sentry | ✓ | `sentry` | SDK, `sentry.*.config.*` |
| | Rollbar | ✓ | `rollbar` | SDK |
| | Bugsnag | | `bugsnag` | SDK |
| Monitoring & alerts | Prometheus Alertmanager | ✓ (firing now) | `alertmanager` | `alertmanager.yml`, client libraries |
| | Grafana Alerting | | `grafana` | Grafana in compose files |
| | Datadog | ✓ (events + logs) | `datadog` (template below) | `dd-trace`, `datadog.yaml` |
| | New Relic | | `newrelic` | agent in dependencies |
| | AWS CloudWatch | | `cloudwatch` (SNS or EventBridge) | AWS SDK, Serverless, CDK |
| | PagerDuty | ✓ | `pagerduty` (v3 webhooks) | mentioned in config |
| | Opsgenie | ✓ | `opsgenie` | mentioned in config |
| | Splunk | | `splunk` | Splunk libraries |
| Logs | Grafana Loki | ✓ (LogQL) | | Loki/Promtail config or image |
| | Elasticsearch / OpenSearch | ✓ | | Filebeat/Logstash, client libraries |
| Databases | PostgreSQL, MySQL, MongoDB, Redis | via Loki/Elasticsearch | `logs?source=database` | drivers, Prisma provider, compose images |
| Tickets | Jira | ✓ | `jira` | issue keys in commits |
| | Linear | | `linear` | `linear.app` links |

Any other tool can post the generic format to `/api/events` (see below).

## Setting it up

### 1. Tell AEIP its public address (needed for webhooks only)

In `services/llm-service/.env`:

```
AEIP_PUBLIC_URL=https://aeip-api.example.com   # what the tools can reach; shown in the webhook URLs
AEIP_INGEST_KEY=<random secret>               # recommended: webhooks must send it (?key=, header or Bearer)
```

For a local demo, a tunnel such as `ngrok http 8001` gives you a public URL.

### 2. Pull connectors

1. Put the tool's token in `services/llm-service/.env`, using the variable named on the page
   (for example `SENTRY_AUTH_TOKEN`). Then restart the service. Read-only tokens are enough.
2. On the Integrations page, open the tool, fill in the plain settings (organisation, project, base URL, query)
   and click **Connect**. This needs the admin role.
3. Click **Pull now** (member role), or set `AEIP_SYNC_MINUTES=10` so the service pulls by itself.

Each pull starts 10 minutes before the previous one ended, and event ids remove the duplicates. A Loki pull pages through
busy windows (up to 20,000 lines per pull).

**One Loki query for app and database logs:** Loki's *Treat as* setting applies to the whole query. If the
streams carry a label `aeip_source` (`app` or `database`), AEIP uses it per stream instead, so database lines
are read as database events (lock timeouts, deadlocks, migrations, slow queries) and app lines as app errors.
`payflow-demo` sets this label from a Docker label in its Grafana Alloy config.

**Why tokens are not typed into the page:** they stay in the service's environment, so they are never sent
through the browser, written to AEIP's cache, or shown back to anyone. If two repositories need different
tokens for the same tool, a connector can name another variable. That variable must start with the tool's
own prefix (for example `SENTRY_AUTH_TOKEN_SHOP`). This stops a setting from making AEIP send an unrelated
secret, such as `GITHUB_TOKEN`, to a URL. If an API redirects to another host, the token is dropped from the
redirected request.

### 3. Webhooks

Open the tool on the page, copy the URL, and paste it where the page says. Each tool's setup line names the
exact menu and which events to tick. Two tools let you write the webhook body yourself; use these bodies:

**Datadog** (Integrations → Webhooks → payload):

```json
{"id": "$ID", "alert_id": "$ALERT_ID", "title": "$EVENT_TITLE", "transition": "$ALERT_TRANSITION",
 "alert_type": "$ALERT_TYPE", "date": "$DATE", "tags": "$TAGS", "body": "$EVENT_MSG", "url": "$LINK",
 "priority": "$PRIORITY"}
```

Then mention `@webhook-<name>` in the monitors that should reach AEIP.

**Argo CD** (`argocd-notifications-cm`):

```yaml
service.webhook.aeip: |
  url: https://aeip-api.example.com/api/events/argocd?repository=owner/name&key=<AEIP_INGEST_KEY>
  headers: [{name: Content-Type, value: application/json}]
template.aeip-sync: |
  webhook:
    aeip:
      method: POST
      body: |
        {"app": "{{.app.metadata.name}}", "phase": "{{.app.status.operationState.phase}}",
         "healthStatus": "{{.app.status.health.status}}", "revision": "{{.app.status.sync.revision}}",
         "time": "{{.app.status.operationState.finishedAt}}", "message": "{{.app.status.operationState.message}}",
         "namespace": "{{.app.spec.destination.namespace}}"}
```

Subscribe the `on-sync-succeeded`, `on-sync-failed` and `on-health-degraded` triggers to it.

**AWS CloudWatch via SNS:** SNS first sends a subscription confirmation. AEIP does not open links that
arrive in webhook bodies. It returns the confirm link in its response and prints it in the service log; an
admin opens that link once.

**Kubernetes:** to send cluster warnings once, or from a CronJob:

```
kubectl get events -A -o json | curl -X POST -H "Content-Type: application/json" --data-binary @- \
  "https://aeip-api.example.com/api/events/kubernetes?repository=owner/name&key=..."
```

Only `Warning` events and `ScalingReplicaSet` are kept. Pod names are reduced to their workload name
(`payments-7d9f8b6c4-xk2lq` → `payments`).

### 4. Logs and anything else

```
curl -X POST --data-binary @postgres.log -H "Content-Type: text/plain" \
  "https://aeip-api.example.com/api/events/logs?repository=owner/name&source=database&service=payments-db"

curl -X POST -H "Content-Type: application/json" "https://aeip-api.example.com/api/events?repository=owner/name" \
  -d '{"source": "deploy", "kind": "deploy.succeeded", "time": "2026-09-15T10:00:00Z",
       "title": "Deployed v2.3", "service": "payments", "commit": "abc1234"}'
```

`source` is one of `deploy`, `app`, `database`, `alert`, `ci`, `vcs`, `infra`, `ticket`.

## How the data is used

| What arrives | Becomes | Role in an incident |
|---|---|---|
| Deploys (Vercel, Netlify, Render, Heroku, GitLab, Argo CD, Jenkins/CircleCI/Azure jobs named *deploy*/*release*) | `deploy.*` | Root-cause candidates, linked to the commits they shipped |
| Flag changes (LaunchDarkly, Unleash), Terraform applies | `flag.changed`, `config.terraform_applied` | Root-cause candidates of type *config* |
| Errors (Sentry, Rollbar, Bugsnag, logs) | `error`, with the stack-trace files | Signals; their files are compared with each candidate's changed files |
| Alerts (PagerDuty, Opsgenie, Datadog, Grafana, New Relic, CloudWatch, Splunk, Alertmanager) | `alert.firing` / `alert.resolved` | Signals; incident start and recovery |
| Kubernetes warnings, Heroku crashes, Argo CD degraded | `infra.*` | Signals |
| CI runs, commits, tickets | `ci.*`, `commit`, `ticket.*` | Context on the timeline |

## Limits

- Alertmanager keeps no history, so a pull only sees alerts that are firing now. Use its webhook for the full record.
- CloudWatch Logs, New Relic, Bugsnag, Splunk, Linear, Unleash, Terraform Cloud, Azure DevOps, Argo CD and
  Kubernetes have no pull connector yet: use their webhook. Pulling CloudWatch would need AWS request signing.
- Slack and Teams are not read: chat history needs a bot with broad permissions, and its content is not
  structured enough to place on a timeline.
- Detection reads up to 40 files. A tool that is configured only in a dashboard, with no trace in the
  repository, shows up under "other supported tools" and can be connected from there.
