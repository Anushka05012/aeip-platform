"""Which delivery and operations tools does a repository use? Read it from the repository itself.

A project leaves traces of its tools in its files: `vercel.json`, a `Jenkinsfile`, `@sentry/nextjs` in
package.json, `pagerduty_configs` in alertmanager.yml, a Terraform module, Jira keys in commit messages.
The catalogue below lists, for every tool AEIP can take data from, those traces and how the data
arrives (webhook, pull connector, log upload, or built in), so the Integrations page can show
"you use these 7 tools; 3 already send data; here is how to connect the other 4".

Detection only reads file names and a bounded set of small manifest files; it never runs anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable

CATEGORIES = {
    "ci": "CI/CD", "deploy": "Deploys & hosting", "infra": "Infrastructure & feature flags",
    "errors": "Error tracking", "alerts": "Monitoring & alerts", "logs": "Logs", "database": "Databases",
    "tickets": "Issue tracking",
}

_MANIFEST = re.compile(r"(^|/)(package\.json|requirements[\w.-]*\.txt|pyproject\.toml|Pipfile|setup\.(py|cfg)|go\.mod|"
                       r"Gemfile|pom\.xml|build\.gradle(\.kts)?|composer\.json|Cargo\.toml|[\w.-]+\.csproj|schema\.prisma|"
                       r"\.env\.example)$")
_COMPOSE = re.compile(r"(^|/)(docker-)?compose[\w.-]*\.ya?ml$")
_WORKFLOW = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
_HEROKU_APP = re.compile(r"^app\.json$")  # root only: Expo and others use app.json too
_ALERTING = re.compile(r"(^|/)(alertmanager|prometheus)[\w.-]*\.ya?ml$")
_K8S_DIR = re.compile(r"(^|/)(k8s|kubernetes|kube|helm|charts|manifests|deploy|deployment|argocd|gitops)/[^/]+\.ya?ml$")
_TERRAFORM = re.compile(r"\.tf$")
_SKIP = re.compile(r"(^|/)(node_modules|vendor|dist|build|\.venv|venv|site-packages|third_party|\.next)/")

SCOPES: dict[str, Callable[[str], bool]] = {
    "manifest": lambda path: bool(_MANIFEST.search(path)),
    "compose": lambda path: bool(_COMPOSE.search(path)),
    "workflow": lambda path: bool(_WORKFLOW.search(path)),
    "yaml": lambda path: path.endswith((".yml", ".yaml")),
    "terraform": lambda path: bool(_TERRAFORM.search(path)),
    "app.json": lambda path: bool(_HEROKU_APP.search(path)),
    "any": lambda path: True,
}
MAX_FILES_READ = 40
MAX_FILE_CHARS = 200_000


@dataclass(frozen=True)
class Tool:
    id: str
    name: str
    category: str
    webhook: str | None = None  # /api/events/<webhook>
    pull: str | None = None  # connectors.CONNECTORS key
    builtin: bool = False  # GitHub: read with the repository analysis
    logs: bool = False  # send logs to /api/events/logs
    paths: tuple[str, ...] = ()  # regexes over repository paths
    content: tuple[tuple[str, str], ...] = ()  # (scope, regex) over file text
    setup: str = ""  # where the webhook is configured in the tool
    providers: tuple[str, ...] = ()  # event attributes.provider values that prove data is arriving

    def public(self) -> dict[str, object]:
        return {"id": self.id, "name": self.name, "category": self.category, "categoryLabel": CATEGORIES[self.category],
                "webhook": self.webhook, "pull": self.pull, "builtin": self.builtin, "logs": self.logs, "setup": self.setup}


_DB_SETUP = ("Send the database's logs (slow queries, deadlocks, migrations) to /api/events/logs?source=database, "
             "or pull them through the Loki or Elasticsearch connector with 'Treat as: database'.")

TOOLS: tuple[Tool, ...] = (
    # CI/CD
    Tool("github-actions", "GitHub Actions", "ci", builtin=True, paths=(r"^\.github/workflows/[^/]+\.ya?ml$",),
         setup="Read automatically when the repository is analysed (runs, failed jobs, logs)."),
    Tool("gitlab", "GitLab CI/CD", "ci", webhook="gitlab", pull="gitlab", paths=(r"(^|/)\.gitlab-ci\.ya?ml$",),
         setup="GitLab project > Settings > Webhooks: tick Push, Pipeline and Deployment events.", providers=("gitlab",)),
    Tool("jenkins", "Jenkins", "ci", webhook="jenkins", pull="jenkins", paths=(r"(^|/)Jenkinsfile[\w.-]*$",),
         setup="Install the Notification plugin; job > Job Notifications > JSON over HTTP, event: Job finalized.",
         providers=("jenkins",)),
    Tool("circleci", "CircleCI", "ci", webhook="circleci", pull="circleci", paths=(r"^\.circleci/config\.ya?ml$",),
         setup="CircleCI project settings > Webhooks: event Workflow Completed.", providers=("circleci",)),
    Tool("azure-devops", "Azure Pipelines", "ci", webhook="azure-devops", paths=(r"(^|/)azure-pipelines[\w.-]*\.ya?ml$",),
         setup="Project settings > Service hooks > Web Hooks: Build completed and Code pushed.", providers=("azure-devops",)),
    # Deploys and hosting
    Tool("github-deployments", "GitHub Deployments", "deploy", webhook="github",
         content=(("workflow", r"(?m)^\s+environment:"),),
         setup="Repository > Settings > Webhooks: content type JSON, event Deployment statuses.", providers=("github",)),
    Tool("vercel", "Vercel", "deploy", webhook="vercel", pull="vercel", paths=(r"(^|/)vercel\.json$", r"^\.vercel/"),
         content=(("manifest", r'"vercel"\s*:'), ("workflow", r"(?i)vercel")),
         setup="Vercel team settings > Webhooks: deployment.created / succeeded / error / canceled.", providers=("vercel",)),
    Tool("netlify", "Netlify", "deploy", webhook="netlify", pull="netlify", paths=(r"(^|/)netlify\.toml$",),
         content=(("manifest", r'"netlify-cli"'), ("workflow", r"(?i)netlify")),
         setup="Site configuration > Notifications > Deploy notifications > HTTP POST request (succeeded, failed, started).",
         providers=("netlify",)),
    Tool("render", "Render", "deploy", webhook="render", pull="render", paths=(r"(^|/)render\.ya?ml$",),
         setup="Render workspace settings > Webhooks: deploy started / ended, server failed / available.",
         providers=("render",)),
    Tool("heroku", "Heroku", "deploy", webhook="heroku", pull="heroku", paths=(r"^Procfile$",),
         content=(("workflow", r"(?i)heroku"), ("app.json", r'(?i)"buildpacks"|heroku')),
         setup="heroku webhooks:add -i api:release,api:build,dyno -l notify -u <webhook URL> -a <app>", providers=("heroku",)),
    Tool("kubernetes", "Kubernetes", "deploy", webhook="kubernetes",
         paths=(r"(^|/)Chart\.ya?ml$", r"(^|/)kustomization\.ya?ml$", _K8S_DIR.pattern),
         content=(("yaml", r"(?m)^kind:\s*(Deployment|StatefulSet|DaemonSet|CronJob)\s*$"),),
         setup="kubectl get events -A -o json | curl -X POST -H 'Content-Type: application/json' --data-binary @- <webhook URL>"
               " (or point an event exporter at it).", providers=("kubernetes",)),
    Tool("argocd", "Argo CD", "deploy", webhook="argocd", content=(("yaml", r"argoproj\.io/"),),
         setup="argocd-notifications-cm: a webhook service plus the template in docs/INTEGRATIONS.md.", providers=("argocd",)),
    # Infrastructure and flags
    Tool("terraform", "Terraform", "infra", webhook="terraform", paths=(_TERRAFORM.pattern,),
         setup="Terraform Cloud workspace > Settings > Notifications > Webhook: Completed and Errored.",
         providers=("terraform",)),
    Tool("launchdarkly", "LaunchDarkly", "infra", webhook="launchdarkly", pull="launchdarkly",
         content=(("manifest", r"(?i)launchdarkly"),),
         setup="Integrations > Webhooks: policy for flag changes in the environments you deploy.", providers=("launchdarkly",)),
    Tool("unleash", "Unleash", "infra", webhook="unleash", content=(("manifest", r"(?i)unleash"),),
         setup="Integrations > Webhook addon: feature events, JSON body.", providers=("unleash",)),
    # Errors
    Tool("sentry", "Sentry", "errors", webhook="sentry", pull="sentry",
         paths=(r"(^|/)sentry\.(client|server|edge)\.config\.\w+$", r"(^|/)sentry\.properties$", r"(^|/)\.sentryclirc$"),
         content=(("manifest", r"(?i)@sentry/[\w-]+|sentry[-_]sdk|getsentry/sentry|sentry-ruby|sentry-raven|io\.sentry"),),
         setup="Settings > Integrations > Internal integration: webhook URL, alert rule action and issue + error events.",
         providers=("sentry",)),
    Tool("rollbar", "Rollbar", "errors", webhook="rollbar", pull="rollbar", content=(("manifest", r"(?i)rollbar"),),
         setup="Project settings > Notifications > Webhook: New item, Reactivated item, 10^n occurrences.",
         providers=("rollbar",)),
    Tool("bugsnag", "Bugsnag", "errors", webhook="bugsnag", content=(("manifest", r"(?i)bugsnag"),),
         setup="Project settings > Data forwarding / Integrations > Webhook.", providers=("bugsnag",)),
    # Monitoring and alerts
    Tool("prometheus", "Prometheus Alertmanager", "alerts", webhook="alertmanager", pull="alertmanager",
         paths=(_ALERTING.pattern,),
         content=(("manifest", r"prom-client|prometheus[_-]client|prometheus/client_golang|micrometer-registry-prometheus"),
                  ("compose", r"prom/(prometheus|alertmanager)")),
         setup="alertmanager.yml: receivers > webhook_configs > url: <webhook URL>, send_resolved: true.",
         providers=("alertmanager",)),
    Tool("grafana", "Grafana Alerting", "alerts", webhook="grafana", paths=(r"(^|/)grafana/",),
         content=(("compose", r"grafana/grafana"),),
         setup="Alerting > Contact points > Webhook: the URL below.", providers=("grafana",)),
    Tool("datadog", "Datadog", "alerts", webhook="datadog", pull="datadog", paths=(r"(^|/)datadog\.ya?ml$",),
         content=(("manifest", r"(?i)dd-trace|ddtrace|datadog"), ("compose", r"datadog/agent|DD_API_KEY")),
         setup="Integrations > Webhooks: the URL below and the payload template in docs/INTEGRATIONS.md; "
               "mention @webhook-aeip in monitors.", providers=("datadog",)),
    Tool("newrelic", "New Relic", "alerts", webhook="newrelic", paths=(r"(^|/)newrelic\.(ini|js|cjs|yml)$",),
         content=(("manifest", r"(?i)newrelic"),),
         setup="Alerts > Destinations > Webhook, then add it to a workflow (default payload).", providers=("newrelic",)),
    Tool("cloudwatch", "AWS CloudWatch", "alerts", webhook="cloudwatch",
         paths=(r"(^|/)serverless\.ya?ml$", r"(^|/)cdk\.json$", r"(^|/)samconfig\.toml$"),
         content=(("manifest", r"(?i)aws-sdk|@aws-sdk/|boto3|aws-cdk"),),
         setup="SNS topic for the alarms > HTTPS subscription to the URL below (AEIP returns the confirm link).",
         providers=("cloudwatch",)),
    Tool("pagerduty", "PagerDuty", "alerts", webhook="pagerduty", pull="pagerduty",
         content=(("any", r"(?i)pagerduty"),),
         setup="Integrations > Generic Webhooks (v3): incident.triggered, incident.resolved.", providers=("pagerduty",)),
    Tool("opsgenie", "Opsgenie", "alerts", webhook="opsgenie", pull="opsgenie", content=(("any", r"(?i)opsgenie"),),
         setup="Settings > Integrations > Webhook: Create and Close alert actions.", providers=("opsgenie",)),
    Tool("splunk", "Splunk", "alerts", webhook="splunk", content=(("manifest", r"(?i)splunk"),),
         setup="Saved search > Edit alert > Add action: Webhook.", providers=("splunk",)),
    # Logs
    Tool("loki", "Grafana Loki", "logs", pull="loki", logs=True,
         paths=(r"(^|/)(loki|promtail|alloy)[\w.-]*\.(ya?ml|river|alloy)$",),
         content=(("compose", r"grafana/(loki|promtail|alloy)"),),
         setup="Pull connector: AEIP queries Loki with your LogQL.", providers=("loki",)),
    Tool("elasticsearch", "Elasticsearch / OpenSearch", "logs", pull="elasticsearch", logs=True,
         paths=(r"(^|/)(filebeat|metricbeat|logstash)[\w.-]*\.(ya?ml|conf)$",),
         content=(("manifest", r"(?i)@elastic/elasticsearch|elasticsearch|opensearch"),
                  ("compose", r"(?i)elasticsearch|opensearch|kibana")),
         setup="Pull connector: AEIP searches the log indices you name.", providers=("elasticsearch",)),
    # Databases (data arrives as logs)
    Tool("postgres", "PostgreSQL", "database", logs=True,
         content=(("manifest", r'(?i)psycopg|asyncpg|"pg"\s*:|provider\s*=\s*"postgres(ql)?"|postgresql'),
                  ("compose", r"(?i)image:\s*\S*postgres")), setup=_DB_SETUP),
    Tool("mysql", "MySQL / MariaDB", "database", logs=True,
         content=(("manifest", r'(?i)mysqlclient|pymysql|"mysql2?"\s*:|provider\s*=\s*"mysql"|mariadb'),
                  ("compose", r"(?i)image:\s*\S*(mysql|mariadb)")), setup=_DB_SETUP),
    Tool("mongodb", "MongoDB", "database", logs=True,
         content=(("manifest", r'(?i)pymongo|"mongoose"|"mongodb"\s*:|provider\s*=\s*"mongodb"|motor'),
                  ("compose", r"(?i)image:\s*\S*mongo")), setup=_DB_SETUP),
    Tool("redis", "Redis", "database", logs=True,
         content=(("manifest", r'(?i)"(io)?redis"\s*:|\bredis[=<>~\s"]|redis-py|go-redis'), ("compose", r"(?i)image:\s*\S*redis")),
         setup=_DB_SETUP),
    # Tickets
    Tool("jira", "Jira", "tickets", webhook="jira", pull="jira", content=(("any", r"(?i)atlassian\.net|jira"),),
         setup="Jira settings > System > WebHooks: Issue created and updated.", providers=("jira",)),
    Tool("linear", "Linear", "tickets", webhook="linear", content=(("any", r"(?i)linear\.app"),),
         setup="Linear settings > API > Webhooks: Issues.", providers=("linear",)),
)
TOOLS_BY_ID = {tool.id: tool for tool in TOOLS}

_ISSUE_KEY = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d{1,6}\b")


@dataclass
class Detection:
    tool: str
    evidence: list[str] = field(default_factory=list)

    def add(self, text: str) -> None:
        if text not in self.evidence and len(self.evidence) < 3:
            self.evidence.append(text)


def files_to_read(paths: Iterable[str]) -> list[str]:
    """The small set of files whose text detection needs, in priority order, capped."""
    wanted, rest = [], []
    for path in paths:
        if _SKIP.search(path):
            continue
        if (_MANIFEST.search(path) or _COMPOSE.search(path) or _WORKFLOW.search(path) or _ALERTING.search(path)
                or _HEROKU_APP.search(path)):
            wanted.append(path)
        elif _TERRAFORM.search(path) or _K8S_DIR.search(path) or path.endswith((".yml", ".yaml")):
            rest.append(path)
    # Shallow files first: the root manifest says more than a fixture three folders down.
    ordered = sorted(wanted, key=lambda item: (item.count("/"), item)) + sorted(rest, key=lambda item: (item.count("/"), item))
    return ordered[:MAX_FILES_READ]


def detect_tools(paths: Iterable[str], read: Callable[[str], str | None],
                 commit_messages: Iterable[str] = ()) -> dict[str, list[str]]:
    """tool id -> evidence lines (at most 3), for every tool with a trace in the repository."""
    paths = [path for path in paths if not _SKIP.search(path)]
    found: dict[str, Detection] = {}

    def hit(tool: str, evidence: str) -> None:
        found.setdefault(tool, Detection(tool)).add(evidence)

    for tool in TOOLS:
        for pattern in tool.paths:
            regex = re.compile(pattern)
            match = next((path for path in paths if regex.search(path)), None)
            if match:
                hit(tool.id, f"{match} in the repository")
    texts: dict[str, str] = {}
    for path in files_to_read(paths):
        text = read(path)
        if text:
            texts[path] = text[:MAX_FILE_CHARS]
    for tool in TOOLS:
        for scope, pattern in tool.content:
            regex = re.compile(pattern)
            for path, text in texts.items():
                if not SCOPES[scope](path):
                    continue
                match = regex.search(text)
                if match:
                    hit(tool.id, f"{path} mentions {match.group(0).strip()[:40]}")
                    break
    keys = [key for message in commit_messages for key in _ISSUE_KEY.findall(message or "")
            if not key.startswith(("UTF-", "ISO-", "SHA-", "CVE-", "RFC-", "HTTP-", "GH-", "PR-"))]
    if len(keys) >= 3 and "linear" not in found:
        hit("jira", f"{len(keys)} issue keys in commit messages (e.g. {keys[0]})")
    return {key: value.evidence for key, value in found.items()}
