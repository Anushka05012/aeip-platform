"""Integrations: for one repository, which tools it uses, which already send data, and how to connect the rest.

Joins three things per tool in tool_detection.TOOLS:

* detection: traces of the tool in the repository's files (tool_detection.py);
* arrival: events already stored from that tool, pushed by webhook or pulled (EventStore);
* connection: the webhook URL to paste into the tool, and the pull connector's settings and last sync
  (connectors.py). Pulls run on demand and, when AEIP_SYNC_MINUTES is set, on a timer.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .connectors import CONNECTORS, ConnectorError, ConnectorStore, Http, SyncResult, clean_settings, env_name, \
    resolve_secrets, run_connector
from .events import EventStore
from .tool_detection import TOOLS, TOOLS_BY_ID, detect_tools


class IntegrationHub:
    def __init__(self, events: EventStore, cache_dir: Path | None, http_factory: Callable[[], Http] = Http,
                 environ: dict[str, str] | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self.events = events
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.directory = cache_dir / "integrations" if cache_dir else None
        self.store = ConnectorStore(cache_dir / "connectors" if cache_dir else None)
        self.http_factory = http_factory
        self.environ = environ
        self._detections: dict[str, dict[str, Any]] = {}
        self._sync_lock = threading.Lock()

    # -- detection --------------------------------------------------------------------------------
    def detection(self, repository: str) -> dict[str, Any] | None:
        key = repository.lower()
        if key not in self._detections and self.directory:
            path = self._path(repository)
            if path.exists():
                try:
                    self._detections[key] = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    pass
        return self._detections.get(key)

    def detect(self, repository: str, paths: list[str], read: Callable[[str], str | None],
               commit_messages: list[str], source: str) -> dict[str, Any]:
        result = {"detectedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": source,
                  "filesScanned": len(paths), "tools": detect_tools(paths, read, commit_messages)}
        self._detections[repository.lower()] = result
        if self.directory:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._path(repository).write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result

    def _path(self, repository: str) -> Path:
        assert self.directory is not None
        return self.directory / f"{repository.lower().replace('/', '__')}.json"

    # -- overview ---------------------------------------------------------------------------------
    def overview(self, repository: str) -> dict[str, Any]:
        detection = self.detection(repository) or {}
        detected = detection.get("tools", {})
        configured = self.store.get(repository)
        arrivals: dict[str, dict[str, Any]] = {}
        for event in self.events.list(repository):
            provider = str(event.attributes.get("provider") or "")
            if provider:
                slot = arrivals.setdefault(provider, {"events": 0, "last": None})
                slot["events"] += 1
                slot["last"] = event.time.isoformat()
        base = os.environ.get("AEIP_PUBLIC_URL", "http://localhost:8001").rstrip("/")
        key_note = "&key=<AEIP_INGEST_KEY>" if os.environ.get("AEIP_INGEST_KEY") else ""
        tools = []
        for tool in TOOLS:
            received = {"events": 0, "last": None}
            for provider in tool.providers:
                slot = arrivals.get(provider)
                if slot:
                    received["events"] += slot["events"]
                    received["last"] = max(filter(None, [received["last"], slot["last"]]), default=None)
            pull = None
            if tool.pull:
                connector = CONNECTORS[tool.pull]
                state = configured.get(tool.pull, {})
                settings = state.get("settings")
                _, missing = resolve_secrets(connector, settings or {}, self.environ)
                overrides = (settings or {}).get("env", {})
                pull = {**connector.public(), "configured": settings is not None,
                        "settings": {key: value for key, value in (settings or {}).items() if key != "env"},
                        "secrets": [{"key": item.key, "label": item.label, "env": env_name(item, overrides),
                                     "required": item.required,
                                     "set": bool((os.environ if self.environ is None else self.environ)
                                                 .get(env_name(item, overrides)))}
                                    for item in connector.fields if item.secret],
                        "ready": not missing, "lastSync": state.get("lastSync"), "syncedUntil": state.get("syncedUntil")}
            webhook = None
            if tool.webhook:
                path = f"/api/events/{tool.webhook}?repository={quote(repository, safe='/')}"
                webhook = {"path": path, "url": f"{base}{path}{key_note}"}
            last_sync = (pull or {}).get("lastSync") or {}
            status = ("connected" if received["events"] or tool.builtin or (pull and pull["configured"] and last_sync.get("ok"))
                      else "detected" if tool.id in detected else "available")
            if pull and pull["configured"] and last_sync and not last_sync.get("ok"):
                status = "error"
            tools.append({**tool.public(), "status": status, "detected": tool.id in detected,
                          "evidence": detected.get(tool.id, []), "received": received, "pullConnector": pull,
                          "webhookEndpoint": webhook,
                          "logsEndpoint": {"url": f"{base}/api/events/logs?repository={quote(repository, safe='/')}"
                                                  f"&source={'database' if tool.category == 'database' else 'app'}{key_note}"}
                          if tool.logs else None})
        order = {"error": 0, "detected": 1, "connected": 2, "available": 3}
        tools.sort(key=lambda item: (order[item["status"]] if item["detected"] or item["status"] != "available" else 4,
                                     item["category"], item["name"]))
        in_use = [item for item in tools if item["detected"] or item["status"] in ("connected", "error")]
        return {"repository": repository, "detection": {key: value for key, value in detection.items() if key != "tools"} or None,
                "summary": {"inUse": len(in_use), "connected": sum(item["status"] == "connected" for item in in_use),
                            "needsSetup": sum(item["status"] in ("detected", "error") for item in in_use)},
                "autoSyncMinutes": auto_sync_minutes(), "publicUrl": base, "ingestKeyRequired": bool(key_note),
                "tools": tools}

    # -- connectors -------------------------------------------------------------------------------
    def configure(self, repository: str, tool_id: str, settings: Any) -> dict[str, Any]:
        tool = TOOLS_BY_ID.get(tool_id)
        connector_id = tool.pull if tool else (tool_id if tool_id in CONNECTORS else None)
        if not connector_id:
            raise ValueError(f"{tool_id!r} has no pull connector; connect it with its webhook.")
        cleaned = None if settings is None else clean_settings(CONNECTORS[connector_id], settings)
        self.store.configure(repository, connector_id, cleaned)
        return self.overview(repository)

    def sync(self, repository: str, tool_id: str | None = None) -> dict[str, Any]:
        configured = self.store.get(repository)
        if tool_id:
            tool = TOOLS_BY_ID.get(tool_id)
            connector_id = tool.pull if tool else tool_id
            if connector_id not in configured or "settings" not in configured.get(connector_id, {}):
                raise ValueError(f"Set up the {tool.name if tool else tool_id} connector first.")
            targets = [connector_id]
        else:
            targets = [key for key, value in configured.items() if "settings" in value and key in CONNECTORS]
        results = []
        with self._sync_lock:
            for connector_id in targets:
                state = configured[connector_id]
                try:
                    events, until = run_connector(CONNECTORS[connector_id], state["settings"], state.get("syncedUntil"),
                                                  self.http_factory(), now=self.clock(),
                                                  environ=self.environ)
                    added = self.events.add(repository, events)
                    result = SyncResult(connector_id, True, len(events), added)
                except ConnectorError as exc:
                    result, until = SyncResult(connector_id, False, error=str(exc)), None
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    result, until = SyncResult(connector_id, False,
                                               error=f"Unexpected response from {CONNECTORS[connector_id].name}: {exc}"), None
                self.store.record(repository, result, until)
                results.append(result.to_json())
        return {"repository": repository, "results": results, "integrations": self.overview(repository)}

    def sync_everything(self) -> None:
        for repository in self.store.repositories():
            try:
                self.sync(repository)
            except Exception as exc:  # a timer must never die
                print(f"[integrations] auto-sync of {repository} failed: {exc!r}")


def auto_sync_minutes() -> int:
    try:
        return max(0, int(os.environ.get("AEIP_SYNC_MINUTES", "0")))
    except ValueError:
        return 0


def start_auto_sync(hub: IntegrationHub) -> threading.Thread | None:
    minutes = auto_sync_minutes()
    if not minutes:
        return None
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(max(1, minutes) * 60):
            hub.sync_everything()

    thread = threading.Thread(target=loop, name="aeip-auto-sync", daemon=True)
    thread.start()
    return thread
