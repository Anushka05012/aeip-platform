"""Integrations: webhook adapters for the wider tool stack, pull connectors, tool detection, the hub and the API."""

import io
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.connectors import CONNECTORS, ConnectorError, Http, clean_settings, resolve_secrets, run_connector
from src.events import EventStore, parse_time
from src.integrations import IntegrationHub
from src.tool_adapters import TOOL_ADAPTERS
from src.tool_detection import TOOLS, detect_tools, files_to_read
from src.web_api import IntelligenceDemoService
from tests.test_access_control import call, dashboard
from tests.test_events import _post, _serve

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)


# -- webhook adapters -----------------------------------------------------------------------------

WEBHOOKS = [
    ("gitlab", {"object_kind": "pipeline", "project": {"path_with_namespace": "acme/api"},
                "object_attributes": {"id": 7, "status": "failed", "ref": "main", "sha": "abc1234",
                                      "finished_at": "2026-09-15 10:00:00 UTC"}}, ("ci", "ci.failed", "error")),
    ("gitlab", {"object_kind": "deployment", "status": "success", "deployment_id": 3, "environment": "production",
                "sha": "abc1234", "status_changed_at": "2026-09-15 10:00:00 +0000"}, ("deploy", "deploy.succeeded", "info")),
    ("gitlab", {"object_kind": "push", "ref": "refs/heads/main", "commits": [
        {"id": "abc1234", "message": "fix cart\n\nbody", "timestamp": "2026-09-15T10:00:00+02:00",
         "added": ["src/a.py"], "modified": ["src/b.py"], "removed": []}]}, ("vcs", "commit", "info")),
    ("jenkins", {"name": "deploy-prod", "build": {"number": 41, "phase": "FINALIZED", "status": "FAILURE",
                                                  "timestamp": 1789000000000, "duration": 60000,
                                                  "scm": {"commit": "abc1234"}}}, ("deploy", "deploy.failed", "error")),
    ("jenkins", {"name": "unit-tests", "build": {"number": 9, "phase": "COMPLETED", "status": "UNSTABLE",
                                                 "timestamp": 1789000000000}}, ("ci", "ci.unstable", "warning")),
    ("circleci", {"type": "workflow-completed", "happened_at": "2026-09-15T10:00:00Z",
                  "workflow": {"id": "w1", "name": "build-and-test", "status": "failed"},
                  "pipeline": {"vcs": {"revision": "abc1234", "branch": "main"}}}, ("ci", "ci.failed", "error")),
    ("azure-devops", {"eventType": "build.complete", "resource": {"id": 5, "result": "succeeded",
                                                                  "finishTime": "2026-09-15T10:00:00Z",
                                                                  "definition": {"name": "release-pipeline"}}},
     ("deploy", "deploy.succeeded", "info")),
    ("argocd", {"app": "payments", "phase": "Failed", "revision": "abc1234def", "time": "2026-09-15T10:00:00Z"},
     ("deploy", "deploy.failed", "error")),
    ("argocd", {"app": "payments", "healthStatus": "Degraded", "time": "2026-09-15T10:00:00Z"},
     ("infra", "infra.degraded", "error")),
    ("netlify", {"id": "d1", "state": "error", "name": "shop", "context": "production",
                 "created_at": "2026-09-15T10:00:00Z", "error_message": "Build script returned non-zero"},
     ("deploy", "deploy.failed", "error")),
    ("heroku", {"resource": "release", "action": "update", "data": {
        "id": "r1", "status": "succeeded", "version": 12, "description": "Deploy abc1234",
        "app": {"name": "shop"}, "updated_at": "2026-09-15T10:00:00Z"}}, ("deploy", "deploy.succeeded", "info")),
    ("heroku", {"resource": "dyno", "data": {"state": "crashed", "name": "web.1", "app": {"name": "shop"},
                                            "updated_at": "2026-09-15T10:00:00Z"}}, ("infra", "infra.crashed", "error")),
    ("kubernetes", {"items": [
        {"type": "Warning", "reason": "BackOff", "message": "Back-off restarting failed container",
         "involvedObject": {"kind": "Pod", "name": "payments-7d9f8b6c4-xk2lq", "namespace": "prod"},
         "lastTimestamp": "2026-09-15T10:00:00Z", "metadata": {"uid": "u1"}},
        {"type": "Normal", "reason": "Pulled", "lastTimestamp": "2026-09-15T10:00:00Z"}]}, ("infra", "infra.backoff", "error")),
    ("terraform", {"workspace_name": "prod-network", "run_id": "run-1", "run_message": "Widen SG",
                   "notifications": [{"trigger": "run:completed", "run_status": "applied",
                                      "run_updated_at": "2026-09-15T10:00:00Z"}]},
     ("infra", "config.terraform_applied", "info")),
    ("launchdarkly", {"_id": "a1", "kind": "flag", "name": "new-checkout", "titleVerb": "turned on the flag",
                      "date": 1789000000000, "member": {"firstName": "Ada", "lastName": "L"},
                      "target": {"resources": ["proj/default:env/production:flag/new-checkout"]}},
     ("infra", "flag.changed", "info")),
    ("unleash", {"id": 4, "type": "feature-environment-enabled", "featureName": "fast-search",
                 "createdAt": "2026-09-15T10:00:00Z", "environment": "production"}, ("infra", "flag.changed", "info")),
    ("rollbar", {"event_name": "new_item", "data": {"url": "https://rollbar.com/x", "item": {
        "id": 99, "title": "TypeError: x is undefined", "level": 40, "environment": "production",
        "last_occurrence": {"timestamp": 1789000000, "code_version": "abc1234",
                            "body": {"trace": {"frames": [{"filename": "src/cart.js", "lineno": 3, "method": "sum"}]}}}}}},
     ("app", "error", "error")),
    ("bugsnag", {"project": {"name": "shop"}, "trigger": {"type": "firstException"}, "error": {
        "id": "e1", "errorId": "g1", "exceptionClass": "NoMethodError", "message": "undefined method",
        "receivedAt": "2026-09-15T10:00:00Z", "severity": "error",
        "stackTrace": [{"file": "app/models/cart.rb", "lineNumber": 4, "inProject": True}]}}, ("app", "error", "error")),
    ("pagerduty", {"event": {"event_type": "incident.triggered", "occurred_at": "2026-09-15T10:00:00Z",
                             "data": {"id": "P1", "title": "API down", "urgency": "high",
                                      "service": {"summary": "payments"}}}}, ("alert", "alert.firing", "critical")),
    ("pagerduty", {"event": {"event_type": "incident.resolved", "occurred_at": "2026-09-15T10:30:00Z",
                             "data": {"id": "P1", "title": "API down"}}}, ("alert", "alert.resolved", "info")),
    ("opsgenie", {"action": "Create", "alert": {"alertId": "o1", "message": "CPU high", "priority": "P2",
                                                "createdAt": 1789000000000}}, ("alert", "alert.firing", "error")),
    ("datadog", {"id": "123", "alert_id": "m9", "title": "[Triggered] p95 latency", "transition": "Triggered",
                 "date": 1789000000000, "tags": "service:payments,env:prod"}, ("alert", "alert.firing", "error")),
    ("datadog", {"id": "124", "alert_id": "m9", "title": "[Recovered] p95 latency", "transition": "Recovered",
                 "date": 1789000060000}, ("alert", "alert.resolved", "info")),
    ("grafana", {"status": "firing", "alerts": [{"status": "firing", "labels": {"alertname": "HighCPU"},
                                                 "annotations": {}, "startsAt": "2026-09-15T10:00:00Z",
                                                 "fingerprint": "g1"}]}, ("alert", "alert.firing", "warning")),
    ("newrelic", {"issueId": "n1", "title": ["Error rate > 5%"], "state": "ACTIVATED", "priority": "CRITICAL",
                  "createdAt": 1789000000000}, ("alert", "alert.firing", "critical")),
    ("cloudwatch", {"Type": "Notification", "Timestamp": "2026-09-15T10:00:00Z", "Message": json.dumps({
        "AlarmName": "RDS-CPU", "NewStateValue": "ALARM", "NewStateReason": "Threshold crossed",
        "StateChangeTime": "2026-09-15T10:00:00.000+0000",
        "Trigger": {"Dimensions": [{"name": "DBInstanceIdentifier", "value": "payments-db"}]}})},
     ("alert", "alert.firing", "error")),
    ("cloudwatch", {"detail-type": "CloudWatch Alarm State Change", "time": "2026-09-15T10:05:00Z",
                    "detail": {"alarmName": "RDS-CPU", "state": {"value": "OK"}}}, ("alert", "alert.resolved", "info")),
    ("splunk", {"search_name": "5xx spike", "sid": "s1", "result": {"_time": "1789000000", "_raw": "status=500"}},
     ("alert", "alert.firing", "error")),
    ("jira", {"webhookEvent": "jira:issue_created", "timestamp": 1789000000000, "issue": {
        "key": "PAY-12", "self": "https://acme.atlassian.net/rest/api/2/issue/10001",
        "fields": {"summary": "Checkout fails", "priority": {"name": "Highest"}, "issuetype": {"name": "Bug"}}}},
     ("ticket", "ticket.created", "critical")),
    ("linear", {"type": "Issue", "action": "create", "data": {"id": "l1", "identifier": "ENG-4", "title": "Login 500",
                                                              "priority": 2, "createdAt": "2026-09-15T10:00:00Z"}},
     ("ticket", "ticket.created", "error")),
]


@pytest.mark.parametrize("adapter,payload,expected", WEBHOOKS, ids=[f"{item[0]}-{n}" for n, item in enumerate(WEBHOOKS)])
def test_webhook_adapters_normalise_each_tool(adapter, payload, expected):
    events = TOOL_ADAPTERS[adapter](payload)
    assert events, f"{adapter} produced no event"
    first = events[0]
    assert (first.source, first.kind, first.severity) == expected
    assert first.attributes.get("provider") == adapter
    assert first.time.tzinfo is not None


def test_adapter_details_that_root_cause_needs():
    push = TOOL_ADAPTERS["gitlab"](WEBHOOKS[2][1])[0]
    assert push.files == ("src/a.py", "src/b.py") and push.title == "fix cart" and push.time.hour == 8
    pod = TOOL_ADAPTERS["kubernetes"](WEBHOOKS[12][1])
    assert len(pod) == 1 and pod[0].service == "payments" and pod[0].environment == "prod"
    rollbar = TOOL_ADAPTERS["rollbar"](WEBHOOKS[16][1])[0]
    assert rollbar.files == ("src/cart.js",) and rollbar.commit == "abc1234"
    flag = TOOL_ADAPTERS["launchdarkly"](WEBHOOKS[14][1])[0]
    assert flag.environment == "production" and flag.attributes["actor"] == "Ada L"
    fired, resolved = (TOOL_ADAPTERS["pagerduty"](WEBHOOKS[n][1])[0] for n in (18, 19))
    assert fired.fingerprint == resolved.fingerprint == "pagerduty-P1"
    alarm = TOOL_ADAPTERS["cloudwatch"](WEBHOOKS[25][1])[0]
    assert alarm.service == "payments-db"
    jira = TOOL_ADAPTERS["jira"](WEBHOOKS[28][1])[0]
    assert jira.url == "https://acme.atlassian.net/browse/PAY-12"


def test_adapters_ignore_events_they_do_not_understand():
    assert TOOL_ADAPTERS["gitlab"]({"object_kind": "note"}) == []
    assert TOOL_ADAPTERS["jenkins"]({"name": "x", "build": {"phase": "STARTED"}}) == []
    assert TOOL_ADAPTERS["kubernetes"]({"items": [{"type": "Normal", "reason": "Pulled"}]}) == []
    assert TOOL_ADAPTERS["pagerduty"]({"event": {"event_type": "incident.annotated"}}) == []
    assert TOOL_ADAPTERS["launchdarkly"]({"kind": "member"}) == []


def test_time_formats_from_the_wider_stack():
    assert parse_time("2016-08-12 15:23:28 UTC").isoformat() == "2016-08-12T15:23:28+00:00"
    assert parse_time("2024-01-01T10:00:00.000+0000").isoformat() == "2024-01-01T10:00:00+00:00"
    assert parse_time("2026-09-15T10:00:00+05:30").hour == 4


def test_flag_and_terraform_changes_become_root_cause_candidates():
    from src.incidents import detect_incidents
    from src.domain import RepositorySnapshot
    from src.events import make_event
    flag = TOOL_ADAPTERS["launchdarkly"]({**WEBHOOKS[14][1], "date": "2026-09-15T10:00:00Z"})
    errors = [make_event({"source": "app", "kind": "error", "severity": "error", "title": f"Checkout 500 #{n}",
                          "time": f"2026-09-15T10:0{n + 2}:00Z", "service": "shop"}) for n in range(3)]
    incidents = detect_incidents(RepositorySnapshot("acme/shop", (), (), ()), flag + errors, [])
    assert incidents and incidents[0].candidates[0].kind == "config"


# -- pull connectors ------------------------------------------------------------------------------

class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeApi:
    """Answers by URL substring (first match wins) and remembers every request."""

    def __init__(self, routes):
        self.routes, self.requests = routes, []

    def __call__(self, request, timeout=30):
        self.requests.append(request)
        for key, value in self.routes:
            if key in request.full_url:
                if isinstance(value, int):
                    raise urllib.error.HTTPError(request.full_url, value, "error", {}, None)
                return _Response(json.dumps(value).encode())
        raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)


ENV = {"SENTRY_AUTH_TOKEN": "t", "ROLLBAR_ACCESS_TOKEN": "t", "PAGERDUTY_API_TOKEN": "t", "OPSGENIE_API_KEY": "t",
       "DATADOG_API_KEY": "k", "DATADOG_APP_KEY": "a", "GITLAB_TOKEN": "t", "JENKINS_USER": "u", "JENKINS_API_TOKEN": "t",
       "CIRCLECI_TOKEN": "t", "VERCEL_TOKEN": "t", "RENDER_API_KEY": "t", "NETLIFY_TOKEN": "t", "HEROKU_API_KEY": "t",
       "LAUNCHDARKLY_API_TOKEN": "t", "JIRA_EMAIL": "e@x", "JIRA_API_TOKEN": "t", "LOKI_TOKEN": "t",
       "ELASTIC_API_KEY": "t"}
T = "2026-09-15T10:00:00Z"
PULLS = {
    "sentry": ({"organization": "acme", "project": "api"}, [
        ("/events/latest/", {"entries": [{"type": "exception", "data": {"values": [{"stacktrace": {"frames": [
            {"filename": "src/cart.py", "lineno": 3, "function": "total"}]}}]}}]}),
        ("/issues/?", [{"id": "1", "title": "KeyError", "lastSeen": T, "firstSeen": "2026-09-14T10:00:00Z",
                        "level": "error", "permalink": "https://sentry.io/i/1", "project": {"slug": "api"}}])], 2),
    "rollbar": ({}, [("rollbar.com", {"result": {"items": [{"id": 5, "title": "TypeError", "level": 40,
                                                            "last_occurrence_timestamp": 1789466400}]}})], 1),
    "pagerduty": ({"service_ids": "PS1"}, [("pagerduty.com", {"incidents": [
        {"id": "P1", "title": "down", "created_at": T, "status": "resolved", "last_status_change_at": "2026-09-15T10:30:00Z",
         "urgency": "high", "service": {"summary": "api"}}]})], 2),
    "opsgenie": ({}, [("opsgenie.com", {"data": [{"id": "o1", "message": "CPU", "priority": "P1", "status": "closed",
                                                 "createdAt": T, "updatedAt": "2026-09-15T11:00:00Z"}]})], 2),
    "datadog": ({"logs_query": "status:error"}, [
        ("/logs/events/search", {"data": [{"id": "l1", "attributes": {"timestamp": T, "status": "error",
                                                                      "message": "boom in src/a.py", "service": "api"}}]}),
        ("/api/v1/events", {"events": [{"id": 1, "title": "[Triggered] Latency", "alert_type": "error",
                                        "date_happened": 1789466400, "tags": ["service:api"], "monitor_id": 3}]})], 2),
    "alertmanager": ({"base_url": "http://am:9093"}, [("/api/v2/alerts", [
        {"labels": {"alertname": "HighErrors", "severity": "critical"}, "annotations": {}, "startsAt": T,
         "fingerprint": "f1"}])], 1),
    "loki": ({"base_url": "http://loki:3100", "query": '{app="api"}'}, [("/loki/api/v1/query_range", {"data": {"result": [
        {"stream": {"app": "api"}, "values": [["1789466400000000000", "ERROR payment failed in src/pay.py"],
                                              ["1789466401000000000", '{"level":"info","msg":"ok"}']]}]}})], 1),
    "elasticsearch": ({"base_url": "http://es:9200"}, [("/_search", {"hits": {"hits": [
        {"_index": "logs-1", "_id": "x", "_source": {"@timestamp": T, "message": "db timeout",
                                                     "log": {"level": "error"}, "service": {"name": "api"}}}]}})], 1),
    "gitlab": ({"project": "acme/api"}, [
        ("/pipelines?", [{"id": 1, "status": "failed", "ref": "main", "sha": "abc1234", "updated_at": T}]),
        ("/deployments?", [{"id": 2, "status": "success", "sha": "abc1234", "updated_at": T,
                            "environment": {"name": "production"}}])], 2),
    "jenkins": ({"base_url": "https://ci", "job": "folder/deploy-api"}, [("/job/folder/job/deploy-api/api/json", {"builds": [
        {"number": 3, "result": "FAILURE", "timestamp": 1789466400000, "duration": 1000, "url": "https://ci/3",
         "actions": [{"lastBuiltRevision": {"SHA1": "abc1234"}}]},
        {"number": 4, "building": True, "timestamp": 1789466400000}]})], 1),
    "circleci": ({"project_slug": "gh/acme/api"}, [
        ("/workflow", {"items": [{"id": "w1", "name": "test", "status": "success", "stopped_at": T}]}),
        ("/pipeline", {"items": [{"id": "p1", "created_at": T, "vcs": {"revision": "abc1234", "branch": "main"}}]})], 1),
    "vercel": ({"project": "shop"}, [("vercel.com", {"deployments": [
        {"uid": "d1", "name": "shop", "state": "ERROR", "created": 1789466400000, "target": "production",
         "meta": {"githubCommitSha": "abc1234"}}]})], 1),
    "render": ({"service_id": "srv-1"}, [("render.com", [{"deploy": {"id": "dep1", "status": "build_failed",
                                                                     "createdAt": T, "finishedAt": T}}])], 1),
    "netlify": ({"site_id": "s1"}, [("netlify.com", [{"id": "n1", "state": "ready", "name": "shop", "created_at": T}])], 1),
    "heroku": ({"app": "shop"}, [("heroku.com", [{"id": "r1", "version": 3, "status": "succeeded",
                                                 "description": "Deploy abc1234", "created_at": T}])], 1),
    "launchdarkly": ({"project": "default"}, [("launchdarkly.com", {"items": [
        {"_id": "a", "kind": "flag", "name": "beta", "titleVerb": "turned off", "date": 1789466400000}]})], 1),
    "jira": ({"base_url": "https://acme.atlassian.net", "project": "PAY"}, [("/rest/api/3/search/jql", {"issues": [
        {"id": "1", "key": "PAY-1", "fields": {"summary": "bug", "created": "2026-09-15T10:00:00.000+0000"}}]})], 1),
}


def test_every_connector_has_a_pull_test():
    assert set(PULLS) == set(CONNECTORS)


@pytest.mark.parametrize("connector_id", sorted(PULLS))
def test_pull_connectors_fetch_and_normalise(connector_id):
    settings, routes, expected = PULLS[connector_id]
    api = FakeApi(routes)
    events, until = run_connector(CONNECTORS[connector_id], settings, None, Http(api), now=NOW, environ=ENV)
    assert len(events) == expected, [event.title for event in events]
    assert until == NOW and api.requests
    assert all(request.full_url.startswith(("http://", "https://")) for request in api.requests)


def test_pull_uses_the_token_from_the_environment_and_never_leaks_it():
    api = FakeApi([("pagerduty.com", 401)])
    with pytest.raises(ConnectorError) as error:
        run_connector(CONNECTORS["pagerduty"], {}, None, Http(api), now=NOW, environ={"PAGERDUTY_API_TOKEN": "pd-secret"})
    assert "401" in str(error.value) and "pd-secret" not in str(error.value)
    assert api.requests[0].get_header("Authorization") == "Token token=pd-secret"
    with pytest.raises(ConnectorError, match="PAGERDUTY_API_TOKEN"):
        run_connector(CONNECTORS["pagerduty"], {}, None, Http(api), now=NOW, environ={})


def test_settings_keep_secrets_out_and_limit_variable_overrides():
    sentry = CONNECTORS["sentry"]
    settings = clean_settings(sentry, {"organization": "acme", "project": "api", "token": "should-not-be-kept",
                                       "env": {"token": "SENTRY_AUTH_TOKEN_SHOP"}})
    assert "token" not in settings and settings["env"] == {"token": "SENTRY_AUTH_TOKEN_SHOP"}
    assert settings["base_url"] == "https://sentry.io"
    secrets, missing = resolve_secrets(sentry, settings, {"SENTRY_AUTH_TOKEN_SHOP": "shop-token"})
    assert secrets == {"token": "shop-token"} and not missing
    with pytest.raises(ValueError, match="SENTRY_"):
        clean_settings(sentry, {"organization": "a", "project": "b", "env": {"token": "GITHUB_TOKEN"}})
    with pytest.raises(ValueError, match="http"):
        clean_settings(sentry, {"organization": "a", "project": "b", "base_url": "file:///etc/passwd"})
    with pytest.raises(ValueError, match="required"):
        clean_settings(sentry, {"organization": "a"})


def test_loki_pages_through_busy_windows_and_reads_the_source_label(monkeypatch):
    import src.connectors as connectors

    monkeypatch.setattr(connectors, "LOKI_PAGE", 2)
    pages = [
        {"data": {"result": [{"stream": {"service": "payflow-db", "aeip_source": "database"}, "values": [
            ["1789466400000000000", "ERROR:  canceling statement due to lock timeout"],
            ["1789466401000000000", "ERROR:  deadlock detected"]]}]}},
        {"data": {"result": [{"stream": {"service": "payflow-api", "aeip_source": "app"}, "values": [
            ["1789466402000000000", '{"level":"error","msg":"payment failed","stack":"File \\"/app/src/pay.py\\""}']]}]}},
    ]
    requests = []

    def opener(request, timeout=30):
        requests.append(request.full_url)
        return _Response(json.dumps(pages[len(requests) - 1]).encode())

    events, _ = run_connector(CONNECTORS["loki"], {"base_url": "http://loki:3100", "query": '{service=~"payflow-.+"}'},
                              None, Http(opener), now=NOW, environ={})
    assert len(requests) == 2 and "start=1789466401000000001" in requests[1]
    assert [(event.source, event.kind) for event in events] == [
        ("database", "lock_timeout"), ("database", "deadlock"), ("app", "error")]
    assert events[2].files == ("app/src/pay.py",)


def test_second_sync_starts_where_the_last_one_ended():
    api = FakeApi([("pagerduty.com", {"incidents": []})])
    run_connector(CONNECTORS["pagerduty"], {}, "2026-09-16T11:00:00+00:00", Http(api), now=NOW, environ=ENV)
    assert "since=2026-09-16T10%3A50%3A00Z" in api.requests[0].full_url  # last sync minus the 10-minute overlap


def test_redirects_to_another_host_drop_the_token():
    from src.connectors import _DropAuthOnRedirect
    request = urllib.request.Request("https://api.example.com/x", headers={"Authorization": "Bearer t", "Private-Token": "t"})
    new = _DropAuthOnRedirect().redirect_request(request, None, 302, "Found", {}, "https://evil.example.net/y")
    assert not new.has_header("Authorization") and not new.has_header("Private-token")


# -- detection ------------------------------------------------------------------------------------

REPO_FILES = {
    "package.json": '{"dependencies": {"@sentry/nextjs": "^8", "launchdarkly-node-server-sdk": "7", "pg": "^8"}}',
    "vercel.json": "{}",
    ".github/workflows/deploy.yml": "jobs:\n  deploy:\n    environment: production\n",
    "infra/main.tf": 'terraform { cloud { organization = "acme" } }',
    "ops/alertmanager.yml": "receivers:\n- name: oncall\n  pagerduty_configs:\n  - routing_key: x\n",
    "docker-compose.yml": "services:\n  logs:\n    image: grafana/loki:2.9\n  db:\n    image: postgres:16\n",
    "k8s/api.yaml": "apiVersion: apps/v1\nkind: Deployment\n",
    "node_modules/rollbar/package.json": '{"name": "rollbar"}',
    "src/app.ts": "export const x = 1",
}


def test_detection_reads_the_tools_out_of_the_repository():
    found = detect_tools(REPO_FILES, REPO_FILES.get, ["PAY-12 fix", "PAY-13 add", "PAY-14 bump"])
    for tool in ("sentry", "launchdarkly", "postgres", "vercel", "github-actions", "github-deployments", "terraform",
                 "prometheus", "pagerduty", "loki", "kubernetes", "jira"):
        assert tool in found, tool
    assert "rollbar" not in found  # vendored dependencies are not the project's own tools
    assert any("package.json mentions @sentry/nextjs" in line for line in found["sentry"])
    assert "jenkins" not in found and "datadog" not in found


def test_detection_reads_only_a_bounded_set_of_files():
    paths = [f"pkg{n}/package.json" for n in range(100)] + ["package.json"]
    chosen = files_to_read(paths)
    assert len(chosen) == 40 and chosen[0] == "package.json"


def test_catalogue_points_at_real_adapters_and_connectors():
    from src.tool_adapters import ALL_ADAPTERS
    for tool in TOOLS:
        assert tool.webhook is None or tool.webhook in ALL_ADAPTERS, tool.id
        assert tool.pull is None or tool.pull in CONNECTORS, tool.id
        assert tool.webhook or tool.pull or tool.builtin or tool.logs, tool.id


# -- hub and API ----------------------------------------------------------------------------------

def test_hub_shows_detected_tools_connects_them_and_records_syncs(tmp_path):
    store = EventStore()
    api = FakeApi(PULLS["sentry"][1])
    hub = IntegrationHub(store, tmp_path, lambda: Http(api), environ={"SENTRY_AUTH_TOKEN": "t"}, clock=lambda: NOW)
    hub.detect("acme/shop", list(REPO_FILES), REPO_FILES.get, [], "test")
    tools = {item["id"]: item for item in hub.overview("acme/shop")["tools"]}
    assert tools["sentry"]["status"] == "detected" and tools["sentry"]["pullConnector"]["ready"]
    assert tools["sentry"]["webhookEndpoint"]["url"].endswith("/api/events/sentry?repository=acme/shop")
    assert tools["jenkins"]["status"] == "available"

    hub.configure("acme/shop", "sentry", {"organization": "acme", "project": "api"})
    result = hub.sync("acme/shop", "sentry")
    assert result["results"][0]["ok"] and result["results"][0]["added"] == 2
    tools = {item["id"]: item for item in result["integrations"]["tools"]}
    assert tools["sentry"]["status"] == "connected" and tools["sentry"]["received"]["events"] == 2
    saved = (tmp_path / "connectors" / "acme__shop.json").read_text()
    assert '"t"' not in saved and "syncedUntil" in saved

    hub.configure("acme/shop", "pagerduty", {})
    failed = hub.sync("acme/shop")["results"]
    assert {item["connector"]: item["ok"] for item in failed} == {"sentry": True, "pagerduty": False}
    assert "PAGERDUTY_API_TOKEN" in next(item["error"] for item in failed if item["connector"] == "pagerduty")
    with pytest.raises(ValueError, match="webhook"):
        hub.configure("acme/shop", "terraform", {})


def test_integrations_api_end_to_end(monkeypatch, tmp_path):
    monkeypatch.setenv("AEIP_SERVICE_TOKEN", "svc")
    monkeypatch.setenv("AEIP_PUBLIC_URL", "https://aeip.example.com")
    import src.web_api as web_api
    monkeypatch.setattr(web_api, "CACHE_DIR", tmp_path)
    api = FakeApi(PULLS["vercel"][1])
    service = IntelligenceDemoService(cache_dir=None, connector_http=lambda: Http(api), environ={"VERCEL_TOKEN": "t"})
    server, base = _serve(service)
    try:
        status, body = call(f"{base}/api/integrations", headers=dashboard("viewer"))
        assert status == 200 and body["repository"] == "acme/payments-api"
        tools = {item["id"]: item for item in body["tools"]}
        assert tools["vercel"]["status"] == "connected" and tools["prometheus"]["status"] == "connected"
        assert tools["vercel"]["webhookEndpoint"]["url"].startswith("https://aeip.example.com/api/events/vercel")

        settings = {"tool": "vercel", "settings": {"project": "shop"}}
        assert call(f"{base}/api/integrations/configure", "POST", settings, dashboard("member"))[0] == 403
        assert call(f"{base}/api/integrations/configure", "POST", settings, dashboard("admin"))[0] == 200
        status, body = call(f"{base}/api/integrations/sync", "POST", {"tool": "vercel"}, dashboard("member"))
        assert status == 200 and body["results"][0]["added"] == 1
        assert call(f"{base}/api/integrations/sync", "POST", {"tool": "jenkins"}, dashboard("member"))[0] == 400
    finally:
        server.shutdown()


def test_new_webhook_formats_are_accepted_over_http(monkeypatch):
    monkeypatch.delenv("AEIP_INGEST_KEY", raising=False)
    server, base = _serve(IntelligenceDemoService(cache_dir=None))
    try:
        status, body = _post(f"{base}/api/events/pagerduty?repository=octo/app", WEBHOOKS[18][1])
        assert status == 200 and body["added"] == 1
        status, body = _post(f"{base}/api/events/cloudwatch?repository=octo/app",
                             {"Type": "SubscriptionConfirmation", "SubscribeURL": "https://sns.aws/confirm?x=1"})
        assert status == 200 and body["subscribeUrl"] == "https://sns.aws/confirm?x=1" and body["added"] == 0
        assert _post(f"{base}/api/events/nope?repository=octo/app", {})[0] == 400
    finally:
        server.shutdown()
