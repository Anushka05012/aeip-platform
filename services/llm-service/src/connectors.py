"""Pull connectors: AEIP fetches events from a tool's API instead of waiting for its webhooks.

Webhooks need a public URL and only carry what happens after they are set up. A pull connector works
from a laptop and back-fills the last days, so an incident that already happened can still be explained.

Security:

* Secrets (API tokens) are read from environment variables only (services/llm-service/.env). They are
  never accepted through the API, never stored with the connector settings and never echoed back.
  A repository may name a different variable (e.g. SENTRY_AUTH_TOKEN_SHOP) but only one that starts with
  the connector's own prefix, so a setting cannot make AEIP send an unrelated secret (GITHUB_TOKEN,
  AEIP_SERVICE_TOKEN) to a configured URL.
* Settings are plain values (organisation, project, base URL, query) stored per repository.
* Responses are size-capped and errors are reported without request headers.

Each connector reshapes the API response into the payload the tool's webhook sends and runs the same
adapter, so a pulled event and a pushed one look alike and are deduplicated by id where the tool allows.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .events import SOURCES, OpsEvent, from_alertmanager, from_render, from_sentry, from_vercel, make_event, parse_log_text, \
    parse_time
from .tool_adapters import from_circleci, from_gitlab, from_heroku, from_jenkins, from_jira, from_launchdarkly, \
    from_netlify, from_opsgenie, from_pagerduty

MAX_RESPONSE_BYTES = 10_000_000
DEFAULT_LOOKBACK_DAYS = 7
SYNC_OVERLAP = timedelta(minutes=10)  # re-read a little before the last sync; ids deduplicate


class ConnectorError(RuntimeError):
    """A connector could not fetch; the message is safe to show (no secrets)."""


# -- HTTP -----------------------------------------------------------------------------------------

class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect to another host must not carry the API token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlparse(newurl).netloc != urllib.parse.urlparse(req.full_url).netloc:
            for name in ("Authorization", "Private-token", "Dd-api-key", "Dd-application-key", "Circle-token",
                         "X-rollbar-access-token"):
                new.remove_header(name)
        return new


Opener = Callable[..., Any]


class Http:
    def __init__(self, opener: Opener | None = None) -> None:
        self._open = opener or urllib.request.build_opener(_DropAuthOnRedirect()).open

    def json(self, url: str, headers: dict[str, str] | None = None, body: Any = None) -> Any:
        if urllib.parse.urlparse(url).scheme not in ("http", "https"):
            raise ConnectorError("Only http(s) URLs can be fetched.")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET", headers={
            "Accept": "application/json", "User-Agent": "aeip-intelligence",
            **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})})
        host = urllib.parse.urlparse(url).netloc
        try:
            with self._open(request, timeout=30) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            hint = {401: "the token was rejected", 403: "the token lacks permission",
                    404: "not found: check the settings", 429: "rate limited, try again later"}.get(exc.code, "")
            raise ConnectorError(f"{host} returned HTTP {exc.code}{': ' + hint if hint else ''}.") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise ConnectorError(f"Could not reach {host}.") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ConnectorError(f"{host} returned more than 10 MB; narrow the query.")
        try:
            return json.loads(raw or b"null")
        except json.JSONDecodeError as exc:
            raise ConnectorError(f"{host} did not return JSON.") from exc


# -- connector definitions ------------------------------------------------------------------------

@dataclass(frozen=True)
class Field:
    key: str
    label: str
    secret: bool = False  # read from the environment variable `env`, never stored
    env: str = ""
    required: bool = True
    default: str = ""
    help: str = ""


@dataclass(frozen=True)
class Context:
    settings: dict[str, str]
    secrets: dict[str, str]
    since: datetime
    until: datetime
    http: Http

    def get(self, key: str) -> str:
        return self.settings.get(key, "")

    def base(self, key: str = "base_url") -> str:
        return self.get(key).rstrip("/")


@dataclass(frozen=True)
class Connector:
    id: str
    name: str
    fields: tuple[Field, ...]
    fetch: Callable[[Context], list[OpsEvent]]
    note: str = ""

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "note": self.note,
                "fields": [{"key": item.key, "label": item.label, "secret": item.secret, "env": item.env,
                            "required": item.required, "default": item.default, "help": item.help}
                           for item in self.fields]}


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def _after(value: Any, since: datetime) -> bool:
    try:
        return parse_time(value) >= since
    except (ValueError, TypeError):
        return True


# Errors -------------------------------------------------------------------------------------------

def fetch_sentry(ctx: Context) -> list[OpsEvent]:
    base = ctx.base() or "https://sentry.io"
    headers = {"Authorization": f"Bearer {ctx.secrets['token']}"}
    org, project = urllib.parse.quote(ctx.get("organization")), urllib.parse.quote(ctx.get("project"))
    issues = ctx.http.json(f"{base}/api/0/projects/{org}/{project}/issues/?statsPeriod=14d"
                           f"&query={urllib.parse.quote('is:unresolved')}&limit=50", headers) or []
    events: list[OpsEvent] = []
    for index, issue in enumerate(issues if isinstance(issues, list) else []):
        if not _after(issue.get("lastSeen"), ctx.since):
            continue
        exception: dict[str, Any] = {}
        if index < 10:  # stack frames (the files that failed) come from the latest event of the top issues
            latest = ctx.http.json(f"{base}/api/0/issues/{urllib.parse.quote(str(issue.get('id')))}/events/latest/", headers) or {}
            exception = next((entry.get("data", {}) for entry in latest.get("entries", []) if entry.get("type") == "exception"), {})
        payload = {"data": {"event": {
            "event_id": f"issue-{issue.get('id')}-{issue.get('lastSeen')}", "title": issue.get("title"),
            "timestamp": issue.get("lastSeen"), "level": issue.get("level"), "culprit": issue.get("culprit"),
            "project": issue.get("project") or {}, "web_url": issue.get("permalink"), "exception": exception}}}
        latest_events = [make_event({**event.to_json(), "fingerprint": f"sentry-{issue.get('id')}"})
                         for event in from_sentry(payload)]
        events += latest_events
        if latest_events and _after(issue.get("firstSeen"), ctx.since) and issue.get("firstSeen") != issue.get("lastSeen"):
            events.append(make_event({**latest_events[0].to_json(), "id": f"sentry-issue-{issue.get('id')}-first",
                                      "time": issue.get("firstSeen"), "title": f"First seen: {issue.get('title')}"}))
    return events


def fetch_rollbar(ctx: Context) -> list[OpsEvent]:
    body = ctx.http.json("https://api.rollbar.com/api/1/items?status=active",
                         {"X-Rollbar-Access-Token": ctx.secrets["token"]}) or {}
    events = []
    for item in _get_list(body, "result", "items"):
        when = item.get("last_occurrence_timestamp")
        if not when or not _after(when, ctx.since):
            continue
        level = item.get("level")
        events.append(make_event({
            "id": f"rollbar-{item.get('id')}-{item.get('total_occurrences', '')}", "source": "app", "kind": "error",
            "time": when, "title": item.get("title") or "Rollbar item", "environment": item.get("environment") or "",
            "severity": {10: "debug", 20: "info", 30: "warning", 40: "error", 50: "critical"}.get(level, level or "error"),
            "fingerprint": f"rollbar-{item.get('id')}", "attributes": {"provider": "rollbar"}}))
    return events


# Alerts and on-call ------------------------------------------------------------------------------

def fetch_pagerduty(ctx: Context) -> list[OpsEvent]:
    params = [("since", _iso(ctx.since)), ("until", _iso(ctx.until)), ("limit", "100"), ("time_zone", "UTC")]
    params += [("service_ids[]", item.strip()) for item in ctx.get("service_ids").split(",") if item.strip()]
    body = ctx.http.json(f"https://api.pagerduty.com/incidents?{urllib.parse.urlencode(params)}",
                         {"Authorization": f"Token token={ctx.secrets['token']}",
                          "Accept": "application/vnd.pagerduty+json;version=2"}) or {}
    events: list[OpsEvent] = []
    for incident in body.get("incidents", []):
        events += from_pagerduty({"event": {"event_type": "incident.triggered", "occurred_at": incident.get("created_at"),
                                            "data": incident}})
        if incident.get("status") == "resolved":
            events += from_pagerduty({"event": {"event_type": "incident.resolved",
                                                "occurred_at": incident.get("last_status_change_at"), "data": incident}})
    return events


def fetch_opsgenie(ctx: Context) -> list[OpsEvent]:
    base = ctx.base() or "https://api.opsgenie.com"
    query = " AND ".join(filter(None, [f"createdAt>{_ms(ctx.since)}", ctx.get("query")]))
    body = ctx.http.json(f"{base}/v2/alerts?{urllib.parse.urlencode({'query': query, 'limit': 100, 'sort': 'createdAt', 'order': 'asc'})}",
                         {"Authorization": f"GenieKey {ctx.secrets['token']}"}) or {}
    events: list[OpsEvent] = []
    for alert in body.get("data", []):
        shaped = {**alert, "alertId": alert.get("id")}
        events += from_opsgenie({"action": "Create", "alert": shaped})
        if alert.get("status") == "closed":
            events += from_opsgenie({"action": "Close", "alert": shaped})
    return events


def fetch_datadog(ctx: Context) -> list[OpsEvent]:
    api = f"https://api.{ctx.get('site') or 'datadoghq.com'}"
    headers = {"DD-API-KEY": ctx.secrets["api_key"], "DD-APPLICATION-KEY": ctx.secrets["app_key"]}
    params = {"start": int(ctx.since.timestamp()), "end": int(ctx.until.timestamp())}
    if ctx.get("tags"):
        params["tags"] = ctx.get("tags")
    body = ctx.http.json(f"{api}/api/v1/events?{urllib.parse.urlencode(params)}", headers) or {}
    events: list[OpsEvent] = []
    for item in body.get("events", []):
        title = str(item.get("title") or "")
        alert_type = str(item.get("alert_type") or "info")
        tags = item.get("tags") or []
        tag = lambda name: next((value.split(":", 1)[1] for value in tags if value.startswith(f"{name}:")), "")  # noqa: E731
        if alert_type in ("error", "warning", "success") and item.get("source_type_name", "").lower() in ("monitor alert", "alert", ""):
            firing = alert_type != "success" and not title.startswith("[Recovered")
            events.append(make_event({
                "id": f"datadog-{item.get('id')}", "source": "alert", "kind": "alert.firing" if firing else "alert.resolved",
                "time": item.get("date_happened"), "title": re.sub(r"^\[[^\]]+\]\s*", "", title) or "Datadog alert",
                "message": item.get("text") or "", "severity": ("warning" if alert_type == "warning" else "error") if firing else "info",
                "service": tag("service"), "environment": tag("env"), "url": item.get("url") or "",
                "fingerprint": f"datadog-{item.get('monitor_id') or re.sub(r'^\[[^\]]+\]\s*', '', title)}",
                "attributes": {"provider": "datadog"}}))
        else:
            events.append(make_event({
                "id": f"datadog-{item.get('id')}", "source": "deploy" if "deploy" in title.lower() else "infra",
                "kind": "deploy.succeeded" if "deploy" in title.lower() else "infra.event", "time": item.get("date_happened"),
                "title": title or "Datadog event", "message": item.get("text") or "", "service": tag("service"),
                "environment": tag("env"), "attributes": {"provider": "datadog"}}))
    if ctx.get("logs_query"):
        logs = ctx.http.json(f"{api}/api/v2/logs/events/search", headers, {
            "filter": {"query": ctx.get("logs_query"), "from": _iso(ctx.since), "to": _iso(ctx.until)},
            "sort": "timestamp", "page": {"limit": 500}}) or {}
        for item in logs.get("data", []):
            attrs = item.get("attributes") or {}
            extra = attrs.get("attributes") or {}
            events.append(make_event({
                "id": f"datadog-log-{item.get('id')}", "source": ctx.get("logs_source") or "app",
                "kind": "error" if attrs.get("status") in ("error", "critical", "emergency", "alert") else "log",
                "time": attrs.get("timestamp"), "title": str(attrs.get("message") or "")[:300] or "log",
                "message": str(_get_nested(extra, "error", "stack") or ""), "severity": attrs.get("status") or "info",
                "service": attrs.get("service") or "", "attributes": {"provider": "datadog"}}))
    return events


def fetch_alertmanager(ctx: Context) -> list[OpsEvent]:
    headers = {"Authorization": f"Bearer {ctx.secrets['token']}"} if ctx.secrets.get("token") else {}
    alerts = ctx.http.json(f"{ctx.base()}/api/v2/alerts?active=true&silenced=false&inhibited=false", headers) or []
    shaped = [{**alert, "status": "firing"} for alert in alerts if isinstance(alert, dict)]
    return from_alertmanager({"alerts": shaped})


# Logs --------------------------------------------------------------------------------------------

LOKI_PAGE = 2000
LOKI_MAX_PAGES = 10
SOURCE_LABEL = "aeip_source"  # a stream label that overrides "Treat as", so one query can carry app and database logs


def fetch_loki(ctx: Context) -> list[OpsEvent]:
    headers = {}
    if ctx.secrets.get("token"):
        headers["Authorization"] = (_basic(ctx.secrets["user"], ctx.secrets["token"]) if ctx.secrets.get("user")
                                    else f"Bearer {ctx.secrets['token']}")
    start, end = _ms(ctx.since) * 1_000_000, _ms(ctx.until) * 1_000_000
    streams: list[dict[str, Any]] = []
    for _ in range(LOKI_MAX_PAGES):  # a busy window has more lines than one response carries: page forward
        params = {"query": ctx.get("query"), "start": str(start), "end": str(end), "limit": str(LOKI_PAGE),
                  "direction": "forward"}
        body = ctx.http.json(f"{ctx.base()}/loki/api/v1/query_range?{urllib.parse.urlencode(params)}", headers) or {}
        page = [stream for stream in _get_list(body, "data", "result") if isinstance(stream, dict)]
        streams += page
        stamps = [int(value[0]) for stream in page for value in stream.get("values") or []]
        if len(stamps) < LOKI_PAGE:
            break
        start = max(stamps) + 1
    events: list[OpsEvent] = []
    for stream in streams:
        labels = stream.get("stream") or {}
        service = labels.get("service_name") or labels.get("app") or labels.get("service") or labels.get("job") or ""
        source = labels.get(SOURCE_LABEL) if labels.get(SOURCE_LABEL) in SOURCES else ctx.get("source") or "app"
        lines = []
        for stamp, line in stream.get("values") or []:
            when = _iso(datetime.fromtimestamp(int(stamp) / 1e9, tz=timezone.utc))
            if line.lstrip().startswith("{"):
                try:
                    record = json.loads(line)
                    record.setdefault("time", when)
                    lines.append(json.dumps(record))
                    continue
                except json.JSONDecodeError:
                    pass
            lines.append(f"{when} {line}")
        events += parse_log_text("\n".join(lines), source, service, labels.get("env", ""),
                                 min_severity=ctx.get("min_severity") or "warning")
    return events


def fetch_elasticsearch(ctx: Context) -> list[OpsEvent]:
    headers = {}
    if ctx.secrets.get("api_key"):
        headers["Authorization"] = f"ApiKey {ctx.secrets['api_key']}"
    elif ctx.secrets.get("username"):
        headers["Authorization"] = _basic(ctx.secrets["username"], ctx.secrets.get("password", ""))
    time_field = ctx.get("time_field") or "@timestamp"
    query = {"size": 1000, "sort": [{time_field: "asc"}], "query": {"bool": {"filter": [
        {"range": {time_field: {"gte": _iso(ctx.since), "lte": _iso(ctx.until)}}},
        *([{"query_string": {"query": ctx.get("query")}}] if ctx.get("query") else [])]}}}
    index = urllib.parse.quote(ctx.get("index") or "logs-*", safe="*,-_.")
    body = ctx.http.json(f"{ctx.base()}/{index}/_search", headers, query) or {}
    events: list[OpsEvent] = []
    for hit in _get_list(body, "hits", "hits"):
        src = hit.get("_source") or {}
        level = _get_nested(src, "log", "level") or src.get("level") or src.get("severity") or "error"
        service = _get_nested(src, "service", "name") or src.get("service") or ""
        message = src.get("message") or _get_nested(src, "error", "message") or json.dumps(src)[:300]
        events.append(make_event({
            "id": f"es-{hit.get('_index')}-{hit.get('_id')}", "source": ctx.get("source") or "app",
            "kind": "error" if str(level).lower() in ("error", "critical", "fatal") else "log",
            "time": _get_nested(src, *time_field.split(".")) or src.get("timestamp"), "title": str(message)[:300],
            "message": str(_get_nested(src, "error", "stack_trace") or _get_nested(src, "error", "stack") or ""),
            "severity": str(level), "service": service if isinstance(service, str) else "",
            "environment": _get_nested(src, "service", "environment") or "", "attributes": {"provider": "elasticsearch"}}))
    return events


# CI/CD and hosting -------------------------------------------------------------------------------

def fetch_gitlab(ctx: Context) -> list[OpsEvent]:
    base = ctx.base() or "https://gitlab.com"
    project = urllib.parse.quote(ctx.get("project"), safe="")
    headers = {"PRIVATE-TOKEN": ctx.secrets["token"]}
    since = urllib.parse.quote(_iso(ctx.since))
    events: list[OpsEvent] = []
    for pipeline in ctx.http.json(f"{base}/api/v4/projects/{project}/pipelines?updated_after={since}&per_page=100",
                                  headers) or []:
        events += from_gitlab({"object_kind": "pipeline", "project": {"path_with_namespace": ctx.get("project")},
                               "object_attributes": {**pipeline, "finished_at": pipeline.get("updated_at"),
                                                     "url": pipeline.get("web_url")}})
    for deployment in ctx.http.json(f"{base}/api/v4/projects/{project}/deployments?updated_after={since}"
                                    f"&order_by=updated_at&per_page=100", headers) or []:
        events += from_gitlab({"object_kind": "deployment", "project": {"path_with_namespace": ctx.get("project")},
                               "status": deployment.get("status"), "deployment_id": deployment.get("id"),
                               "environment": _get_nested(deployment, "environment", "name") or "",
                               "sha": deployment.get("sha"), "status_changed_at": deployment.get("updated_at"),
                               "deployable_url": _get_nested(deployment, "deployable", "web_url") or ""})
    return events


def fetch_jenkins(ctx: Context) -> list[OpsEvent]:
    job = "/".join(f"job/{urllib.parse.quote(part)}" for part in ctx.get("job").strip("/").split("/") if part)
    tree = "builds[number,result,timestamp,duration,url,building,actions[lastBuiltRevision[SHA1]]]{0,50}"
    body = ctx.http.json(f"{ctx.base()}/{job}/api/json?tree={urllib.parse.quote(tree)}",
                         {"Authorization": _basic(ctx.secrets["user"], ctx.secrets["token"])}) or {}
    events: list[OpsEvent] = []
    for build in body.get("builds", []):
        if build.get("building") or not _after(build.get("timestamp"), ctx.since):
            continue
        sha = next((_get_nested(action, "lastBuiltRevision", "SHA1") for action in build.get("actions") or []
                    if isinstance(action, dict) and action.get("lastBuiltRevision")), "")
        events += from_jenkins({"name": ctx.get("job"), "build": {
            "number": build.get("number"), "phase": "COMPLETED", "status": build.get("result"),
            "full_url": build.get("url"), "timestamp": build.get("timestamp"), "duration": build.get("duration", 0),
            "scm": {"commit": sha or ""}}})
    return events


def fetch_circleci(ctx: Context) -> list[OpsEvent]:
    headers = {"Circle-Token": ctx.secrets["token"]}
    slug = "/".join(urllib.parse.quote(part) for part in ctx.get("project_slug").split("/"))
    query = f"?branch={urllib.parse.quote(ctx.get('branch'))}" if ctx.get("branch") else ""
    pipelines = ctx.http.json(f"https://circleci.com/api/v2/project/{slug}/pipeline{query}", headers) or {}
    events: list[OpsEvent] = []
    for pipeline in pipelines.get("items", [])[:20]:
        if not _after(pipeline.get("created_at"), ctx.since):
            continue
        workflows = ctx.http.json(f"https://circleci.com/api/v2/pipeline/{pipeline.get('id')}/workflow", headers) or {}
        for workflow in workflows.get("items", []):
            events += from_circleci({"type": "workflow-completed", "project": {"name": ctx.get("project_slug")},
                                     "pipeline": pipeline, "workflow": {
                                         **workflow, "url": f"https://app.circleci.com/pipelines/workflows/{workflow.get('id')}"}})
    return events


_VERCEL_STATE = {"READY": "deployment.succeeded", "ERROR": "deployment.error", "CANCELED": "deployment.canceled",
                 "BUILDING": "deployment.created", "QUEUED": "deployment.created", "INITIALIZING": "deployment.created"}


def fetch_vercel(ctx: Context) -> list[OpsEvent]:
    params = {"projectId": ctx.get("project"), "limit": "100", "since": str(_ms(ctx.since))}
    if ctx.get("team_id"):
        params["teamId"] = ctx.get("team_id")
    body = ctx.http.json(f"https://api.vercel.com/v6/deployments?{urllib.parse.urlencode(params)}",
                         {"Authorization": f"Bearer {ctx.secrets['token']}"}) or {}
    events: list[OpsEvent] = []
    for item in body.get("deployments", []):
        kind = _VERCEL_STATE.get(str(item.get("state") or item.get("readyState") or ""))
        if kind:
            events += from_vercel({"type": kind, "createdAt": item.get("ready") or item.get("created"), "payload": {
                "name": item.get("name"), "target": item.get("target") or "preview",
                "deployment": {"id": item.get("uid"), "url": item.get("url"), "meta": item.get("meta") or {},
                               "name": item.get("name")}}})
    return events


def fetch_render(ctx: Context) -> list[OpsEvent]:
    service = urllib.parse.quote(ctx.get("service_id"))
    body = ctx.http.json(f"https://api.render.com/v1/services/{service}/deploys?limit=50",
                         {"Authorization": f"Bearer {ctx.secrets['token']}"}) or []
    events: list[OpsEvent] = []
    for row in body if isinstance(body, list) else []:
        deploy = row.get("deploy") or row
        status = str(deploy.get("status", ""))
        if not _after(deploy.get("createdAt"), ctx.since) or status.endswith("in_progress") or status == "created":
            continue
        events += from_render({"type": "deploy_ended", "timestamp": deploy.get("finishedAt") or deploy.get("createdAt"),
                               "data": {"id": deploy.get("id"), "status": "succeeded" if status in ("live", "deactivated")
                                        else status, "serviceName": ctx.get("service_name") or ctx.get("service_id"),
                                        "commitId": _get_nested(deploy, "commit", "id") or ""}})
    return events


def fetch_netlify(ctx: Context) -> list[OpsEvent]:
    site = urllib.parse.quote(ctx.get("site_id"))
    body = ctx.http.json(f"https://api.netlify.com/api/v1/sites/{site}/deploys?per_page=100",
                         {"Authorization": f"Bearer {ctx.secrets['token']}"}) or []
    return [event for deploy in (body if isinstance(body, list) else []) if _after(deploy.get("created_at"), ctx.since)
            for event in from_netlify(deploy)]


def fetch_heroku(ctx: Context) -> list[OpsEvent]:
    app = urllib.parse.quote(ctx.get("app"))
    body = ctx.http.json(f"https://api.heroku.com/apps/{app}/releases", {
        "Authorization": f"Bearer {ctx.secrets['token']}", "Accept": "application/vnd.heroku+json; version=3",
        "Range": "version ..; order=desc, max=100"}) or []
    return [event for release in (body if isinstance(body, list) else []) if _after(release.get("created_at"), ctx.since)
            for event in from_heroku({"resource": "release", "data": {**release, "app": {"name": ctx.get("app")}}})]


# Flags and tickets -------------------------------------------------------------------------------

def fetch_launchdarkly(ctx: Context) -> list[OpsEvent]:
    spec = f"proj/{ctx.get('project') or 'default'}:env/{ctx.get('environment') or '*'}:flag/*"
    body = ctx.http.json(f"https://app.launchdarkly.com/api/v2/auditlog?"
                         f"{urllib.parse.urlencode({'after': _ms(ctx.since), 'limit': 20, 'spec': spec})}",
                         {"Authorization": ctx.secrets["token"]}) or {}
    return [event for item in body.get("items", []) for event in from_launchdarkly(item)]


def fetch_jira(ctx: Context) -> list[OpsEvent]:
    days = max(1, (ctx.until - ctx.since).days + 1)
    jql = ctx.get("jql") or f"created >= -{days}d ORDER BY created DESC"
    if ctx.get("project") and "project" not in jql.lower():
        jql = f'project = "{ctx.get("project")}" AND {jql}'
    params = {"jql": jql, "fields": "summary,priority,status,issuetype,created,updated", "maxResults": "100"}
    body = ctx.http.json(f"{ctx.base()}/rest/api/3/search/jql?{urllib.parse.urlencode(params)}",
                         {"Authorization": _basic(ctx.secrets["email"], ctx.secrets["token"])}) or {}
    return [event for issue in body.get("issues", []) for event in from_jira({
        "webhookEvent": "jira:issue_created", "timestamp": _get_nested(issue, "fields", "created"),
        "issue": {**issue, "self": issue.get("self") or f"{ctx.base()}/rest/api/3/issue/{issue.get('id')}"}})]


def _get_nested(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _get_list(data: Any, *path: str) -> list[Any]:
    value = _get_nested(data, *path)
    return value if isinstance(value, list) else []


_TOKEN = lambda env, label="API token", required=True: Field("token", label, secret=True, env=env, required=required)  # noqa: E731
_BASE = lambda default="", help="": Field("base_url", "Base URL", default=default, required=not default, help=help)  # noqa: E731

CONNECTORS: dict[str, Connector] = {item.id: item for item in [
    Connector("sentry", "Sentry", (_BASE("https://sentry.io", "Change for self-hosted Sentry"),
                                   Field("organization", "Organization slug"), Field("project", "Project slug"),
                                   _TOKEN("SENTRY_AUTH_TOKEN", "Auth token (project:read, event:read)")), fetch_sentry),
    Connector("rollbar", "Rollbar", (_TOKEN("ROLLBAR_ACCESS_TOKEN", "Project access token (read)"),), fetch_rollbar),
    Connector("pagerduty", "PagerDuty", (Field("service_ids", "Service IDs (comma-separated)", required=False),
                                         _TOKEN("PAGERDUTY_API_TOKEN", "REST API key (read-only)")), fetch_pagerduty),
    Connector("opsgenie", "Opsgenie", (_BASE("https://api.opsgenie.com", "https://api.eu.opsgenie.com for EU accounts"),
                                       Field("query", "Extra alert query", required=False, help="e.g. tag=payments"),
                                       _TOKEN("OPSGENIE_API_KEY", "API key (read)")), fetch_opsgenie),
    Connector("datadog", "Datadog", (Field("site", "Site", default="datadoghq.com", required=False,
                                           help="datadoghq.eu, us3.datadoghq.com, ..."),
                                     Field("tags", "Event tags filter", required=False, help="e.g. service:payments"),
                                     Field("logs_query", "Logs query (optional)", required=False,
                                           help="e.g. service:payments status:error"),
                                     Field("api_key", "API key", secret=True, env="DATADOG_API_KEY"),
                                     Field("app_key", "Application key", secret=True, env="DATADOG_APP_KEY")), fetch_datadog),
    Connector("alertmanager", "Prometheus Alertmanager", (_BASE(help="e.g. http://alertmanager:9093"),
                                                          _TOKEN("ALERTMANAGER_TOKEN", "Bearer token", required=False)),
              fetch_alertmanager, "Alertmanager keeps no history: a pull sees only alerts firing now. Use the webhook for the full record."),
    Connector("loki", "Grafana Loki", (_BASE(help="e.g. http://loki:3100 or your Grafana Cloud logs URL"),
                                       Field("query", "LogQL query", help='e.g. {app="payments"} |= "error"'),
                                       Field("source", "Treat as", default="app", required=False,
                                             help="app or database; a stream label aeip_source overrides it"),
                                       Field("user", "User (Grafana Cloud)", secret=True, env="LOKI_USER", required=False),
                                       _TOKEN("LOKI_TOKEN", "Token", required=False)), fetch_loki),
    Connector("elasticsearch", "Elasticsearch / OpenSearch", (
        _BASE(help="e.g. https://my-deployment.es.io:9243"), Field("index", "Index pattern", default="logs-*", required=False),
        Field("query", "Query (Lucene)", required=False, default="log.level:(error OR critical) OR level:(error OR critical)"),
        Field("time_field", "Time field", default="@timestamp", required=False),
        Field("source", "Treat as", default="app", required=False, help="app or database"),
        Field("api_key", "API key", secret=True, env="ELASTIC_API_KEY", required=False),
        Field("username", "Username", secret=True, env="ELASTIC_USERNAME", required=False),
        Field("password", "Password", secret=True, env="ELASTIC_PASSWORD", required=False)), fetch_elasticsearch),
    Connector("gitlab", "GitLab CI/CD", (_BASE("https://gitlab.com", "Change for self-managed GitLab"),
                                         Field("project", "Project path", help="group/project"),
                                         _TOKEN("GITLAB_TOKEN", "Access token (read_api)")), fetch_gitlab),
    Connector("jenkins", "Jenkins", (_BASE(help="e.g. https://jenkins.example.com"),
                                     Field("job", "Job path", help="folder/job-name; jobs named deploy/release count as deploys"),
                                     Field("user", "User", secret=True, env="JENKINS_USER"),
                                     _TOKEN("JENKINS_API_TOKEN")), fetch_jenkins),
    Connector("circleci", "CircleCI", (Field("project_slug", "Project slug", help="gh/org/repo"),
                                       Field("branch", "Branch", required=False),
                                       _TOKEN("CIRCLECI_TOKEN", "Personal API token")), fetch_circleci),
    Connector("vercel", "Vercel", (Field("project", "Project ID or name"), Field("team_id", "Team ID", required=False),
                                   _TOKEN("VERCEL_TOKEN", "Access token")), fetch_vercel),
    Connector("render", "Render", (Field("service_id", "Service ID", help="srv-..."),
                                   Field("service_name", "Service name (for display)", required=False),
                                   _TOKEN("RENDER_API_KEY", "API key")), fetch_render),
    Connector("netlify", "Netlify", (Field("site_id", "Site ID"), _TOKEN("NETLIFY_TOKEN", "Personal access token")),
              fetch_netlify),
    Connector("heroku", "Heroku", (Field("app", "App name"), _TOKEN("HEROKU_API_KEY", "API key")), fetch_heroku),
    Connector("launchdarkly", "LaunchDarkly", (Field("project", "Project key", default="default", required=False),
                                               Field("environment", "Environment key", required=False, help="blank = all"),
                                               _TOKEN("LAUNCHDARKLY_API_TOKEN", "API access token (reader)")),
              fetch_launchdarkly),
    Connector("jira", "Jira", (_BASE(help="https://your-team.atlassian.net"), Field("project", "Project key", required=False),
                               Field("jql", "JQL (optional)", required=False),
                               Field("email", "Account email", secret=True, env="JIRA_EMAIL"),
                               _TOKEN("JIRA_API_TOKEN")), fetch_jira),
]}


# -- settings and sync ----------------------------------------------------------------------------

def _env_prefix(env: str) -> str:
    return env.split("_", 1)[0] + "_"


def resolve_secrets(connector: Connector, settings: dict[str, Any],
                    environ: dict[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """Secret values from the environment and the names of required ones that are missing."""
    environ = os.environ if environ is None else environ
    overrides = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    secrets, missing = {}, []
    for item in connector.fields:
        if not item.secret:
            continue
        name = env_name(item, overrides)
        value = environ.get(name, "")
        if value:
            secrets[item.key] = value
        elif item.required:
            missing.append(name)
    return secrets, missing


def env_name(item: Field, overrides: dict[str, Any]) -> str:
    name = str(overrides.get(item.key) or item.env)
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", name) or not name.startswith(_env_prefix(item.env)):
        return item.env
    return name


def clean_settings(connector: Connector, raw: Any) -> dict[str, Any]:
    """Validate settings from the API: known plain fields only; secrets as env var names, never values."""
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object.")
    settings: dict[str, Any] = {}
    for item in connector.fields:
        if item.secret:
            continue
        value = str(raw.get(item.key) or item.default).strip()[:500]
        if item.required and not value:
            raise ValueError(f"{connector.name}: {item.label} is required.")
        if item.key == "base_url" and value and urllib.parse.urlparse(value).scheme not in ("http", "https"):
            raise ValueError(f"{connector.name}: the base URL must start with http:// or https://.")
        if value:
            settings[item.key] = value
    overrides = raw.get("env") if isinstance(raw.get("env"), dict) else {}
    env = {}
    for item in connector.fields:
        if item.secret and overrides.get(item.key):
            name = str(overrides[item.key]).strip()
            if env_name(item, {item.key: name}) != name:
                raise ValueError(f"{item.label}: the variable must be named like {_env_prefix(item.env)}..., "
                                 "in capitals.")
            env[item.key] = name
    if env:
        settings["env"] = env
    return settings


@dataclass
class SyncResult:
    connector: str
    ok: bool
    received: int = 0
    added: int = 0
    error: str = ""
    time: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def to_json(self) -> dict[str, Any]:
        return {"connector": self.connector, "ok": self.ok, "received": self.received, "added": self.added,
                "error": self.error, "time": self.time}


class ConnectorStore:
    """Per-repository connector settings and last sync results; one JSON file per repository. No secrets."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory
        self._data: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        if directory and directory.exists():
            for path in directory.glob("*.json"):
                try:
                    self._data[path.stem.replace("__", "/")] = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue

    def get(self, repository: str) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data.get(repository.lower(), {})))

    def repositories(self) -> list[str]:
        with self._lock:
            return [key for key, value in self._data.items() if value]

    def configure(self, repository: str, connector: str, settings: dict[str, Any] | None) -> None:
        with self._lock:
            bucket = self._data.setdefault(repository.lower(), {})
            if settings is None:
                bucket.pop(connector, None)
            else:
                bucket[connector] = {**bucket.get(connector, {}), "settings": settings}
            self._save(repository)

    def record(self, repository: str, result: SyncResult, synced_until: datetime | None) -> None:
        with self._lock:
            entry = self._data.setdefault(repository.lower(), {}).setdefault(result.connector, {})
            entry["lastSync"] = result.to_json()
            if synced_until is not None:
                entry["syncedUntil"] = synced_until.isoformat()
            self._save(repository)

    def _save(self, repository: str) -> None:
        if not self.directory:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{repository.lower().replace('/', '__')}.json"
        path.write_text(json.dumps(self._data.get(repository.lower(), {}), indent=2), encoding="utf-8")


def run_connector(connector: Connector, settings: dict[str, Any], synced_until: str | None, http: Http,
                  now: datetime | None = None, environ: dict[str, str] | None = None,
                  lookback_days: int = DEFAULT_LOOKBACK_DAYS) -> tuple[list[OpsEvent], datetime]:
    """Fetch events since the last sync (minus a small overlap), or the last `lookback_days` the first time."""
    now = now or datetime.now(timezone.utc)
    secrets, missing = resolve_secrets(connector, settings, environ)
    if missing:
        raise ConnectorError(f"Set {', '.join(missing)} in services/llm-service/.env and restart the service.")
    since = now - timedelta(days=lookback_days)
    if synced_until:
        try:
            since = max(since, parse_time(synced_until) - SYNC_OVERLAP)
        except ValueError:
            pass
    plain = {key: value for key, value in settings.items() if isinstance(value, str)}
    for item in connector.fields:
        if not item.secret and item.default and not plain.get(item.key):
            plain[item.key] = item.default
    events = connector.fetch(Context(plain, secrets, since, now, http))
    return events, now
