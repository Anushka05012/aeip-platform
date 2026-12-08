"""Webhook adapters for the rest of a typical delivery stack.

events.py covers Vercel, Render, Sentry, GitHub deployments and Alertmanager. This module adds the
other tools teams commonly run, grouped the way an engineer meets them during an outage:

* CI/CD: GitLab, Jenkins, CircleCI, Azure DevOps, Argo CD
* hosting: Netlify, Heroku, Kubernetes events
* infrastructure and flags: Terraform Cloud, LaunchDarkly, Unleash
* errors: Rollbar, Bugsnag
* alerts and on-call: PagerDuty, Opsgenie, Datadog, Grafana, New Relic, AWS CloudWatch, Splunk
* tickets: Jira, Linear

Each adapter takes the JSON the tool already sends and returns `OpsEvent`s in the shared shape, so the
incident engine needs no tool-specific code. Payload fields a tool may leave out are optional here;
when a payload carries no time, the time it arrived is used. The pull connectors (connectors.py) reuse
these adapters by reshaping API responses into the same payloads.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable

from .events import ADAPTERS as BASE_ADAPTERS
from .events import OpsEvent, from_alertmanager, make_event

_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
_DEPLOY_WORDS = re.compile(r"(?i)\b(deploy|deployment|release|rollout|publish|promote)\b|deploy")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get(data: Any, *path: str, default: Any = None) -> Any:
    """Nested lookup that tolerates missing levels: _get(p, "a", "b") == p["a"]["b"] or default."""
    for key in path:
        if not isinstance(data, dict):
            return default
        data = data.get(key)
    return default if data is None else data


def _sha(value: Any) -> str:
    match = _SHA.search(str(value or ""))
    return match.group(0) if match else ""


def _pipeline(name: str, status: str, **fields: Any) -> OpsEvent:
    """A CI run; runs whose name says deploy/release go on the deploy track so they become root-cause candidates."""
    is_deploy = bool(_DEPLOY_WORDS.search(name or ""))
    source = "deploy" if is_deploy else "ci"
    return make_event({"source": source, "kind": f"{source}.{status}",
                       "severity": "error" if status == "failed" else "warning" if status == "unstable" else "info",
                       **fields})


def _with_provider(events: list[OpsEvent], provider: str) -> list[OpsEvent]:
    return [replace(item, attributes={**item.attributes, "provider": provider}) for item in events]


# -- CI/CD ----------------------------------------------------------------------------------------

_GITLAB_STATUS = {"success": "succeeded", "failed": "failed", "canceled": "canceled", "running": "started"}


def from_gitlab(payload: dict[str, Any]) -> list[OpsEvent]:
    """GitLab project webhooks: pipeline, deployment and push events."""
    kind = payload.get("object_kind")
    project = _get(payload, "project", "path_with_namespace", default="")
    if kind == "pipeline":
        attrs = payload.get("object_attributes") or {}
        status = _GITLAB_STATUS.get(str(attrs.get("status", "")))
        if status not in ("succeeded", "failed", "canceled"):
            return []
        name = attrs.get("name") or f"pipeline #{attrs.get('id', '')}"
        return [_pipeline(name, status, **{
            "id": f"gitlab-pipeline-{attrs.get('id')}-{status}" if attrs.get("id") else None,
            "time": attrs.get("finished_at") or attrs.get("created_at") or _now(),
            "title": f"GitLab {name} {status} on {attrs.get('ref', '')}".strip(), "service": project,
            "commit": attrs.get("sha", ""), "url": attrs.get("url") or "",
            "attributes": {"provider": "gitlab", "branch": attrs.get("ref", "")}})]
    if kind == "deployment":
        status = _GITLAB_STATUS.get(str(payload.get("status", "")))
        if not status:
            return []
        environment = payload.get("environment") or ""
        return [make_event({
            "id": f"gitlab-deploy-{payload.get('deployment_id')}-{status}" if payload.get("deployment_id") else None,
            "source": "deploy", "kind": f"deploy.{status}", "time": payload.get("status_changed_at") or _now(),
            "title": f"GitLab deploy {status} ({environment or 'unknown environment'})", "environment": environment,
            "service": project, "commit": payload.get("sha", ""), "url": payload.get("deployable_url") or "",
            "severity": "error" if status == "failed" else "info", "attributes": {"provider": "gitlab"}})]
    if kind == "push":
        events = []
        for commit in (payload.get("commits") or [])[:50]:
            files = [*commit.get("added", []), *commit.get("modified", []), *commit.get("removed", [])]
            message = str(commit.get("message", ""))
            events.append(make_event({
                "id": f"gitlab-commit-{commit.get('id')}" if commit.get("id") else None,
                "source": "vcs", "kind": "commit", "time": commit.get("timestamp") or _now(),
                "title": message.splitlines()[0] if message.strip() else "commit", "message": message,
                "commit": commit.get("id", ""), "url": commit.get("url", ""), "service": project, "files": files,
                "attributes": {"provider": "gitlab", "branch": str(payload.get("ref", "")).removeprefix("refs/heads/")}}))
        return events
    return []


_JENKINS_STATUS = {"SUCCESS": "succeeded", "FAILURE": "failed", "ABORTED": "canceled", "UNSTABLE": "unstable"}


def from_jenkins(payload: dict[str, Any]) -> list[OpsEvent]:
    """Jenkins Notification plugin (JSON, HTTP). Jobs named deploy/release count as deploys."""
    build = payload.get("build") or {}
    status = _JENKINS_STATUS.get(str(build.get("status", "")).upper())
    if build.get("phase") not in ("COMPLETED", "FINALIZED") or not status:
        return []
    name = str(payload.get("name") or payload.get("display_name") or "job")
    started = build.get("timestamp")
    finished = started + build.get("duration", 0) if isinstance(started, (int, float)) else None
    return [_pipeline(name, status, **{
        "id": f"jenkins-{name}-{build.get('number')}" if build.get("number") is not None else None,
        "time": finished or started or _now(), "title": f"Jenkins {name} #{build.get('number', '?')} {status}",
        "service": name, "commit": _get(build, "scm", "commit", default=""),
        "url": build.get("full_url") or build.get("url") or "", "message": str(build.get("log") or "")[-2000:],
        "attributes": {"provider": "jenkins", "branch": _get(build, "scm", "branch", default="")}})]


_CIRCLE_STATUS = {"success": "succeeded", "failed": "failed", "error": "failed", "failing": "failed",
                  "canceled": "canceled", "unauthorized": "failed"}


def from_circleci(payload: dict[str, Any]) -> list[OpsEvent]:
    """CircleCI webhooks: workflow-completed."""
    if payload.get("type") != "workflow-completed":
        return []
    workflow = payload.get("workflow") or {}
    status = _CIRCLE_STATUS.get(str(workflow.get("status", "")))
    if not status:
        return []
    name = workflow.get("name") or "workflow"
    return [_pipeline(name, status, **{
        "id": f"circleci-{workflow.get('id')}" if workflow.get("id") else None,
        "time": workflow.get("stopped_at") or payload.get("happened_at") or _now(),
        "title": f"CircleCI {name} {status} on {_get(payload, 'pipeline', 'vcs', 'branch', default='')}".strip(),
        "service": _get(payload, "project", "name", default=""),
        "commit": _get(payload, "pipeline", "vcs", "revision", default=""), "url": workflow.get("url") or "",
        "attributes": {"provider": "circleci", "branch": _get(payload, "pipeline", "vcs", "branch", default="")}})]


_AZURE_RESULT = {"succeeded": "succeeded", "partiallySucceeded": "unstable", "failed": "failed", "canceled": "canceled"}


def from_azure_devops(payload: dict[str, Any]) -> list[OpsEvent]:
    """Azure DevOps service hooks: build.complete and git.push."""
    kind, resource = payload.get("eventType"), payload.get("resource") or {}
    if kind == "build.complete":
        status = _AZURE_RESULT.get(str(resource.get("result", "")))
        if not status:
            return []
        name = _get(resource, "definition", "name", default="build")
        return [_pipeline(name, status, **{
            "id": f"azure-build-{resource.get('id')}" if resource.get("id") else None,
            "time": resource.get("finishTime") or payload.get("createdDate") or _now(),
            "title": f"Azure Pipelines {name} {status}", "service": _get(resource, "project", "name", default=""),
            "commit": resource.get("sourceVersion", ""),
            "url": _get(resource, "_links", "web", "href", default="") or resource.get("url", ""),
            "attributes": {"provider": "azure-devops",
                           "branch": str(resource.get("sourceBranch", "")).removeprefix("refs/heads/")}})]
    if kind == "git.push":
        return [make_event({
            "id": f"azure-commit-{commit.get('commitId')}" if commit.get("commitId") else None,
            "source": "vcs", "kind": "commit", "time": _get(commit, "author", "date") or payload.get("createdDate") or _now(),
            "title": str(commit.get("comment", "commit")).splitlines()[0], "commit": commit.get("commitId", ""),
            "url": commit.get("url", ""), "service": _get(resource, "repository", "name", default=""),
            "attributes": {"provider": "azure-devops"}}) for commit in (resource.get("commits") or [])[:50]]
    return []


def from_argocd(payload: dict[str, Any]) -> list[OpsEvent]:
    """Argo CD notifications webhook. Argo CD's body is a template; docs/INTEGRATIONS.md gives the one to use."""
    app = payload.get("app") or payload.get("application") or _get(payload, "metadata", "name") or "application"
    phase = str(payload.get("phase") or _get(payload, "status", "operationState", "phase", default="")).lower()
    health = str(payload.get("healthStatus") or _get(payload, "status", "health", "status", default="")).lower()
    revision = payload.get("revision") or _get(payload, "status", "sync", "revision", default="")
    common = {"service": app, "environment": payload.get("environment") or payload.get("namespace") or "",
              "commit": _sha(revision), "url": payload.get("url") or "", "message": payload.get("message") or "",
              "time": payload.get("time") or _get(payload, "status", "operationState", "finishedAt") or _now(),
              "attributes": {"provider": "argocd", "health": health}}
    if health == "degraded":
        return [make_event({**common, "source": "infra", "kind": "infra.degraded", "severity": "error",
                            "title": f"Argo CD: {app} is degraded"})]
    status = {"succeeded": "succeeded", "failed": "failed", "error": "failed", "running": "started"}.get(phase)
    if not status:
        return []
    return [make_event({**common, "source": "deploy", "kind": f"deploy.{status}",
                        "severity": "error" if status == "failed" else "info",
                        "id": f"argocd-{app}-{revision}-{status}" if revision else None,
                        "title": f"Argo CD sync {status}: {app}"})]


# -- hosting --------------------------------------------------------------------------------------

def from_netlify(payload: dict[str, Any]) -> list[OpsEvent]:
    """Netlify deploy notifications (outgoing webhook): the body is the deploy object."""
    status = {"ready": "succeeded", "error": "failed", "building": "started", "enqueued": "started"}.get(
        str(payload.get("state", "")))
    if not status:
        return []
    context = payload.get("context") or ""
    return [make_event({
        "id": f"netlify-{payload.get('id')}-{status}" if payload.get("id") else None,
        "source": "deploy", "kind": f"deploy.{status}",
        "time": payload.get("published_at") or payload.get("updated_at") or payload.get("created_at") or _now(),
        "title": f"Netlify deploy {status}: {payload.get('name') or 'site'} ({context or 'unknown context'})",
        "service": payload.get("name") or "", "environment": context, "commit": payload.get("commit_ref") or "",
        "url": payload.get("deploy_ssl_url") or payload.get("ssl_url") or "",
        "message": payload.get("error_message") or payload.get("title") or "",
        "severity": "error" if status == "failed" else "info",
        "attributes": {"provider": "netlify", "branch": payload.get("branch") or ""}})]


def from_heroku(payload: dict[str, Any]) -> list[OpsEvent]:
    """Heroku app webhooks: release (deploy), build (CI) and dyno crashes."""
    resource, data = payload.get("resource"), payload.get("data") or {}
    app = _get(data, "app", "name", default="")
    when = data.get("updated_at") or data.get("created_at") or _now()
    status = {"succeeded": "succeeded", "failed": "failed"}.get(str(data.get("status", "")))
    if resource == "release" and status:
        description = str(data.get("description", ""))
        return [make_event({
            "id": f"heroku-release-{data.get('id')}-{status}" if data.get("id") else None,
            "source": "deploy", "kind": f"deploy.{status}", "time": when,
            "title": f"Heroku release v{data.get('version', '?')} {status}: {app} ({description[:80]})",
            "service": app, "environment": "production", "commit": _sha(description) if "eploy" in description else "",
            "message": description, "severity": "error" if status == "failed" else "info",
            "attributes": {"provider": "heroku"}})]
    if resource == "build" and status:
        return [make_event({
            "id": f"heroku-build-{data.get('id')}" if data.get("id") else None,
            "source": "ci", "kind": f"ci.{status}", "time": when, "title": f"Heroku build {status}: {app}",
            "service": app, "commit": _get(data, "source_blob", "version", default=""),
            "severity": "error" if status == "failed" else "info", "attributes": {"provider": "heroku"}})]
    if resource == "dyno" and str(data.get("state", "")) == "crashed":
        return [make_event({
            "source": "infra", "kind": "infra.crashed", "time": when, "severity": "error",
            "title": f"Heroku dyno crashed: {app} {data.get('name', '')}".strip(), "service": app,
            "attributes": {"provider": "heroku"}})]
    return []


_K8S_ERRORS = {"backoff", "crashloopbackoff", "oomkilling", "oomkilled", "failed", "failedscheduling", "unhealthy",
               "evicted", "failedmount", "errimagepull", "imagepullbackoff", "failedcreate", "nodenotready"}
_POD_SUFFIX = re.compile(r"(-[a-z0-9]{8,10})?-[a-z0-9]{5}$")


def from_kubernetes(payload: dict[str, Any]) -> list[OpsEvent]:
    """Kubernetes Event objects: `kubectl get events -o json`, or one event from an exporter."""
    items = payload.get("items") if isinstance(payload.get("items"), list) else [payload]
    events = []
    for item in items[:2000]:
        reason, kind = str(item.get("reason", "")), str(item.get("type", "Normal"))
        if kind != "Warning" and reason != "ScalingReplicaSet":
            continue
        target = item.get("involvedObject") or item.get("regarding") or {}
        name = str(target.get("name", ""))
        when = (item.get("lastTimestamp") or item.get("eventTime") or item.get("firstTimestamp")
                or _get(item, "metadata", "creationTimestamp"))
        if not when:
            continue
        uid = _get(item, "metadata", "uid")
        events.append(make_event({
            "id": f"k8s-{uid}-{item.get('count', 1)}" if uid else None,
            "source": "infra", "kind": f"infra.{reason.lower() or 'warning'}", "time": when,
            "severity": "error" if reason.lower() in _K8S_ERRORS else "warning" if kind == "Warning" else "info",
            "title": f"{target.get('kind', 'Object')} {name}: {reason}",
            "message": str(item.get("message") or item.get("note") or ""),
            "service": _POD_SUFFIX.sub("", name) if target.get("kind") == "Pod" else name,
            "environment": target.get("namespace") or _get(item, "metadata", "namespace", default=""),
            "attributes": {"provider": "kubernetes", "count": item.get("count", 1)}}))
    return events


# -- infrastructure and feature flags -------------------------------------------------------------

def from_terraform(payload: dict[str, Any]) -> list[OpsEvent]:
    """Terraform Cloud / Enterprise run notifications. An applied run is a change that can cause an incident."""
    workspace = payload.get("workspace_name") or "workspace"
    events = []
    for note in payload.get("notifications") or []:
        trigger, status = note.get("trigger", ""), note.get("run_status", "")
        if trigger == "run:completed" and status == "applied":
            kind, severity = "config.terraform_applied", "info"
        elif trigger == "run:errored" or status == "errored":
            kind, severity = "infra.apply_failed", "error"
        else:
            continue
        events.append(make_event({
            "id": f"terraform-{payload.get('run_id')}-{kind}" if payload.get("run_id") else None,
            "source": "infra", "kind": kind, "severity": severity,
            "time": note.get("run_updated_at") or payload.get("run_created_at") or _now(),
            "title": f"Terraform {workspace}: {payload.get('run_message') or note.get('message') or status}",
            "message": note.get("message") or "", "service": workspace, "url": payload.get("run_url") or "",
            "attributes": {"provider": "terraform", "organization": payload.get("organization_name") or ""}}))
    return events


_LD_ENV = re.compile(r":env/([^:/]+)")


def from_launchdarkly(payload: dict[str, Any]) -> list[OpsEvent]:
    """LaunchDarkly webhooks (audit-log entries). Flag changes become config candidates for root cause."""
    if payload.get("kind") != "flag":
        return []
    member = payload.get("member") or {}
    actor = " ".join(filter(None, [member.get("firstName"), member.get("lastName")])) or member.get("email", "")
    resources = " ".join(_get(payload, "target", "resources", default=[]) or [])
    environment = _LD_ENV.search(resources)
    verb = payload.get("titleVerb") or "changed"
    return [make_event({
        "id": f"launchdarkly-{payload.get('_id')}" if payload.get("_id") else None,
        "source": "infra", "kind": "flag.changed", "time": payload.get("date") or _now(),
        "title": f"Feature flag {payload.get('name', '?')}: {verb}", "message": payload.get("description") or "",
        "environment": environment.group(1) if environment else "",
        "url": _get(payload, "_links", "canonical", "href", default=""),
        "attributes": {"provider": "launchdarkly", "actor": actor}})]


def from_unleash(payload: dict[str, Any]) -> list[OpsEvent]:
    """Unleash webhook addon: feature toggle events."""
    kind = str(payload.get("type", ""))
    if not kind.startswith("feature"):
        return []
    return [make_event({
        "id": f"unleash-{payload.get('id')}" if payload.get("id") else None,
        "source": "infra", "kind": "flag.changed", "time": payload.get("createdAt") or _now(),
        "title": f"Feature flag {payload.get('featureName', '?')}: {kind.removeprefix('feature-').replace('-', ' ')}",
        "environment": payload.get("environment") or "", "service": payload.get("project") or "",
        "attributes": {"provider": "unleash", "actor": payload.get("createdBy") or ""}})]


# -- errors ---------------------------------------------------------------------------------------

_ROLLBAR_LEVEL = {10: "debug", 20: "info", 30: "warning", 40: "error", 50: "critical"}


def from_rollbar(payload: dict[str, Any]) -> list[OpsEvent]:
    """Rollbar webhooks: new, repeated and reactivated items."""
    if payload.get("event_name") not in ("new_item", "occurrence", "reactivated_item", "exp_repeat_item",
                                         "item_velocity", "reopened_item"):
        return []
    data = payload.get("data") or {}
    item = data.get("item") or {}
    occurrence = item.get("last_occurrence") or data.get("occurrence") or {}
    body = occurrence.get("body") or {}
    trace = body.get("trace") or ((body.get("trace_chain") or [None])[0]) or {}
    frames = trace.get("frames") or []
    stack = "\n".join(f"  at {frame.get('method', '?')} ({frame.get('filename')}:{frame.get('lineno', '?')})"
                      for frame in reversed(frames))
    level = item.get("level") or occurrence.get("level") or "error"
    return [make_event({
        "id": f"rollbar-{item.get('id')}-{item.get('total_occurrences') or occurrence.get('timestamp', '')}"
        if item.get("id") else None,
        "source": "app", "kind": "error", "severity": _ROLLBAR_LEVEL.get(level, level),
        "time": occurrence.get("timestamp") or item.get("last_occurrence_timestamp")
        or item.get("first_occurrence_timestamp") or _now(),
        "title": item.get("title") or _get(trace, "exception", "message", default="Rollbar error"),
        "message": stack, "environment": item.get("environment") or occurrence.get("environment") or "",
        "commit": _sha(occurrence.get("code_version")), "url": data.get("url") or "",
        "fingerprint": f"rollbar-{item.get('id')}" if item.get("id") else "",
        "files": [frame.get("filename") for frame in reversed(frames) if frame.get("filename")][:20],
        "attributes": {"provider": "rollbar"}})]


def from_bugsnag(payload: dict[str, Any]) -> list[OpsEvent]:
    """Bugsnag webhook (data forwarding / notification)."""
    error = payload.get("error") or {}
    if not error:
        return []
    frames = error.get("stackTrace") or []
    in_app = [frame for frame in frames if frame.get("inProject", True)]
    stack = "\n".join(f"  at {frame.get('method', '?')} ({frame.get('file')}:{frame.get('lineNumber', '?')})"
                      for frame in in_app)
    return [make_event({
        "id": f"bugsnag-{error.get('id')}" if error.get("id") else None,
        "source": "app", "kind": "error", "severity": error.get("severity") or "error",
        "time": error.get("receivedAt") or _now(),
        "title": f"{error.get('exceptionClass', 'Error')}: {error.get('message', '')}".strip(": "),
        "message": f"{error.get('context', '')}\n{stack}".strip(), "url": error.get("url") or "",
        "environment": error.get("releaseStage") or "", "service": _get(payload, "project", "name", default=""),
        "fingerprint": f"bugsnag-{error.get('errorId')}" if error.get("errorId") else "",
        "files": [frame.get("file") for frame in in_app if frame.get("file")][:20],
        "attributes": {"provider": "bugsnag", "trigger": _get(payload, "trigger", "type", default="")}})]


# -- alerts and on-call ---------------------------------------------------------------------------

def _alert(provider: str, ref: Any, firing: bool, **fields: Any) -> OpsEvent:
    """One alert transition. Firing and resolved share a fingerprint so the incident engine can pair them."""
    state = "firing" if firing else "resolved"
    when = fields.pop("time", None) or _now()
    return make_event({"id": f"{provider}-{ref}-{state}-{when}" if ref else None, "source": "alert",
                       "kind": f"alert.{state}", "time": when,
                       "fingerprint": f"{provider}-{ref}" if ref else fields.get("title", ""),
                       **fields, "severity": fields.get("severity", "error") if firing else "info",
                       "attributes": {"provider": provider, **fields.get("attributes", {})}})


def from_pagerduty(payload: dict[str, Any]) -> list[OpsEvent]:
    """PagerDuty v3 webhook subscriptions: incident.triggered / acknowledged / resolved."""
    event = payload.get("event") or {}
    kind, data = str(event.get("event_type", "")), event.get("data") or {}
    if kind not in ("incident.triggered", "incident.resolved", "incident.reopened"):
        return []
    return [_alert("pagerduty", data.get("id"), kind != "incident.resolved",
                   time=event.get("occurred_at"), title=data.get("title") or "PagerDuty incident",
                   severity="critical" if data.get("urgency") == "high" else "warning",
                   service=_get(data, "service", "summary", default=""), url=data.get("html_url") or "",
                   attributes={"priority": _get(data, "priority", "summary", default="")})]


_OPSGENIE_PRIORITY = {"P1": "critical", "P2": "error", "P3": "warning", "P4": "info", "P5": "info"}


def from_opsgenie(payload: dict[str, Any]) -> list[OpsEvent]:
    """Opsgenie outgoing webhook: Create and Close actions."""
    action, alert = payload.get("action"), payload.get("alert") or {}
    if action not in ("Create", "Close"):
        return []
    firing = action == "Create"
    return [_alert("opsgenie", alert.get("alertId"), firing,
                   time=alert.get("createdAt") if firing else (alert.get("updatedAt") or alert.get("createdAt")),
                   title=alert.get("message") or "Opsgenie alert", message=alert.get("description") or "",
                   severity=_OPSGENIE_PRIORITY.get(str(alert.get("priority", "")), "error"),
                   service=alert.get("entity") or "", attributes={"tags": alert.get("tags") or []})]


def from_datadog(payload: dict[str, Any]) -> list[OpsEvent]:
    """Datadog webhook integration. Datadog's body is a template; docs/INTEGRATIONS.md gives the one to use."""
    transition = str(payload.get("transition") or payload.get("alert_transition") or "").lower()
    alert_type = str(payload.get("alert_type") or "").lower()
    if not transition and not alert_type:
        return []
    firing = not ("recover" in transition or alert_type == "success")
    tags = payload.get("tags") or ""
    tag_list = [tag.strip() for tag in (tags.split(",") if isinstance(tags, str) else tags) if str(tag).strip()]
    tag_value = lambda name: next((tag.split(":", 1)[1] for tag in tag_list if tag.startswith(f"{name}:")), "")  # noqa: E731
    return [_alert("datadog", payload.get("alert_id") or payload.get("id"), firing,
                   time=payload.get("date") or payload.get("last_updated"),
                   title=payload.get("title") or "Datadog alert", message=payload.get("body") or "",
                   severity="warning" if "warn" in transition or alert_type == "warning" else "error",
                   service=tag_value("service"), environment=tag_value("env"), url=payload.get("url") or payload.get("link") or "",
                   attributes={"tags": tag_list[:20], "priority": payload.get("priority") or ""})]


def from_grafana(payload: dict[str, Any]) -> list[OpsEvent]:
    """Grafana alerting webhook contact point: the Alertmanager shape plus a few Grafana fields."""
    return _with_provider(from_alertmanager(payload), "grafana")


def from_newrelic(payload: dict[str, Any]) -> list[OpsEvent]:
    """New Relic workflow webhook (default payload template)."""
    state = str(payload.get("state") or payload.get("currentState") or "").upper()
    if state not in ("ACTIVATED", "CREATED", "OPEN", "CLOSED"):
        return []
    title = payload.get("title")
    title = title[0] if isinstance(title, list) and title else title
    firing = state != "CLOSED"
    priority = str(payload.get("priority", "")).upper()
    return [_alert("newrelic", payload.get("issueId") or payload.get("incident_id"), firing,
                   time=payload.get("updatedAt") if not firing else (payload.get("createdAt") or payload.get("updatedAt")),
                   title=title or payload.get("condition_name") or "New Relic issue",
                   severity="critical" if priority == "CRITICAL" else "warning" if priority in ("HIGH", "MEDIUM", "LOW") else "error",
                   url=payload.get("issueUrl") or payload.get("incident_url") or "",
                   service=", ".join((_get(payload, "entitiesData", "names", default=[]) or [])[:3]),
                   attributes={"priority": priority})]


def from_cloudwatch(payload: dict[str, Any]) -> list[OpsEvent]:
    """AWS CloudWatch alarms through SNS (HTTPS subscription) or EventBridge (API destination)."""
    if payload.get("Type") == "Notification":
        try:
            alarm = json.loads(payload.get("Message") or "{}")
        except json.JSONDecodeError:
            return []
        if not isinstance(alarm, dict) or "AlarmName" not in alarm:
            return []
        name, state = alarm.get("AlarmName"), str(alarm.get("NewStateValue", ""))
        reason, when = alarm.get("NewStateReason") or "", alarm.get("StateChangeTime") or payload.get("Timestamp")
        dimensions = _get(alarm, "Trigger", "Dimensions", default=[]) or []
    elif payload.get("detail-type") == "CloudWatch Alarm State Change":
        detail = payload.get("detail") or {}
        name, state = detail.get("alarmName"), str(_get(detail, "state", "value", default=""))
        reason, when = _get(detail, "state", "reason", default=""), payload.get("time")
        dimensions = []
    else:
        return []
    if state not in ("ALARM", "OK"):
        return []
    service = next((item.get("value") for item in dimensions
                    if isinstance(item, dict) and item.get("name") in ("ServiceName", "FunctionName", "DBInstanceIdentifier",
                                                                     "LoadBalancer", "AutoScalingGroupName")), "")
    return [_alert("cloudwatch", name, state == "ALARM", time=when, title=f"CloudWatch alarm {name}",
                   message=reason, service=service or "", severity="error")]


def from_splunk(payload: dict[str, Any]) -> list[OpsEvent]:
    """Splunk alert action 'Webhook'."""
    if not payload.get("search_name"):
        return []
    result = payload.get("result") or {}
    return [_alert("splunk", f"{payload.get('search_name')}-{payload.get('sid', '')}", True,
                   time=result.get("_time") or _now(), title=f"Splunk alert: {payload.get('search_name')}",
                   message=str(result.get("_raw") or ""), service=result.get("service") or result.get("source") or "",
                   url=payload.get("results_link") or "", severity="error")]


# -- tickets --------------------------------------------------------------------------------------

_TICKET_PRIORITY = {"highest": "critical", "blocker": "critical", "critical": "critical", "high": "error",
                    "urgent": "critical", "medium": "warning", "low": "info", "lowest": "info"}


def from_jira(payload: dict[str, Any]) -> list[OpsEvent]:
    """Jira webhooks: issue created / updated. Shown on the timeline; tickets are context, not error signals."""
    kind = str(payload.get("webhookEvent", ""))
    if kind not in ("jira:issue_created", "jira:issue_updated"):
        return []
    issue = payload.get("issue") or {}
    fields = issue.get("fields") or {}
    key = issue.get("key", "")
    base = str(issue.get("self", "")).split("/rest/", 1)[0]
    priority = str(_get(fields, "priority", "name", default="")).lower()
    action = "created" if kind.endswith("created") else "updated"
    return [make_event({
        "id": f"jira-{key}-{action}-{payload.get('timestamp', '')}" if key else None,
        "source": "ticket", "kind": f"ticket.{action}",
        "time": payload.get("timestamp") or fields.get("updated") or fields.get("created") or _now(),
        "title": f"{key}: {fields.get('summary', '')}".strip(": "), "severity": _TICKET_PRIORITY.get(priority, "info"),
        "url": f"{base}/browse/{key}" if base and key else "",
        "attributes": {"provider": "jira", "type": _get(fields, "issuetype", "name", default=""),
                       "status": _get(fields, "status", "name", default="")}})]


_LINEAR_PRIORITY = {1: "critical", 2: "error", 3: "warning", 4: "info"}


def from_linear(payload: dict[str, Any]) -> list[OpsEvent]:
    """Linear webhooks: Issue create / update."""
    if payload.get("type") != "Issue" or payload.get("action") not in ("create", "update"):
        return []
    data = payload.get("data") or {}
    action = "created" if payload.get("action") == "create" else "updated"
    return [make_event({
        "id": f"linear-{data.get('id')}-{action}-{data.get('updatedAt', '')}" if data.get("id") else None,
        "source": "ticket", "kind": f"ticket.{action}",
        "time": data.get("updatedAt") if action == "updated" else (data.get("createdAt") or payload.get("createdAt") or _now()),
        "title": f"{data.get('identifier', '')}: {data.get('title', '')}".strip(": "),
        "severity": _LINEAR_PRIORITY.get(data.get("priority"), "info"), "url": data.get("url") or payload.get("url") or "",
        "attributes": {"provider": "linear", "status": _get(data, "state", "name", default="")}})]


TOOL_ADAPTERS: dict[str, Callable[[dict[str, Any]], list[OpsEvent]]] = {
    "gitlab": from_gitlab, "jenkins": from_jenkins, "circleci": from_circleci, "azure-devops": from_azure_devops,
    "argocd": from_argocd, "netlify": from_netlify, "heroku": from_heroku, "kubernetes": from_kubernetes,
    "terraform": from_terraform, "launchdarkly": from_launchdarkly, "unleash": from_unleash,
    "rollbar": from_rollbar, "bugsnag": from_bugsnag, "pagerduty": from_pagerduty, "opsgenie": from_opsgenie,
    "datadog": from_datadog, "grafana": from_grafana, "newrelic": from_newrelic, "cloudwatch": from_cloudwatch,
    "splunk": from_splunk, "jira": from_jira, "linear": from_linear,
}

ALL_ADAPTERS = {**BASE_ADAPTERS, **TOOL_ADAPTERS}
