"""Write a SIMULATED production incident for a real public repository, for the live demo.

Public repositories publish no production errors, so on psf/black the Incidents page has nothing to show.
This script picks a real recent commit that changed a source file, then writes error and alert events
that start 25 minutes after it, with stack traces through the file that commit changed. Sent to AEIP,
they let the jury watch AEIP trace the incident to that commit and check it on GitHub.

Every event is marked "simulated" (attributes.simulated = true, service name ends in "-demo"). Say so in
the demo. AEIP's measured accuracy on incidents comes from the 300-incident benchmark in EVALUATION.md.

    python scripts/make_demo_incident.py --repository psf/black --out ../../demo/black_incident.json
    python scripts/send_events.py --repository psf/black --events ../../demo/black_incident.json

Rerun it on the day if the repository has moved on: AEIP only looks at its last 40 commits.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from src.events import as_utc  # noqa: E402
from src.github_source import GitHubDataSource, is_source_code, is_test_file  # noqa: E402


def pick_commit(github: GitHubDataSource, repository: str, branch: str):
    """The newest of the last 40 default-branch commits that changed a production source file."""
    listing = github._json(f"/repos/{repository}/commits?sha={branch}&per_page=40")
    for item in listing:
        commit = github.fetch_commit(repository, item["sha"])
        files = [path for path in commit.files if is_source_code(path) and not is_test_file(path)]
        if files:
            return commit, files
    raise SystemExit("None of the last 40 commits changed a source file; pick another repository.")


def build(repository: str, commit, files: list[str]) -> dict:
    start = as_utc(commit.authored_at) + timedelta(minutes=25)
    path = files[0]
    module = Path(path).stem
    service = f"{repository.split('/')[-1]}-web-demo"
    at = lambda minutes: (start + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")  # noqa: E731
    trace = (f"Traceback (most recent call last):\n"
             f'  File "app/handlers.py", line 41, in format_request\n'
             f'  File "{path}", line 212, in {module}_visit\n'
             f"AssertionError: INTERNAL ERROR: produced code that is not equivalent to the source")
    simulated = {"simulated": True, "note": "demo incident written by scripts/make_demo_incident.py"}
    errors = [{"source": "app", "kind": "error", "severity": "error", "time": at(minute), "service": service,
               "environment": "production", "title": "INTERNAL ERROR: produced code that is not equivalent to the source",
               "message": trace, "attributes": simulated} for minute in (0, 1, 3, 4, 6, 9, 12)]
    alert = {"source": "alert", "service": service, "environment": "production", "fingerprint": "demo-format-errors",
             "title": f"{service}: formatting error rate above 5%",
             "attributes": {**simulated, "provider": "alertmanager", "alertname": "FormatErrorRate"}}
    return {
        "_about": (f"SIMULATED incident for the AEIP demo. Expected top cause: commit {commit.sha[:7]} "
                   f"({commit.message.splitlines()[0][:80]}), which changed {path}. "
                   f"Check: https://github.com/{repository}/commit/{commit.sha}"),
        "expected": {"commit": commit.sha, "file": path, "commitTime": as_utc(commit.authored_at).isoformat()},
        "events": [
            *errors,
            {**alert, "kind": "alert.firing", "severity": "critical", "time": at(5)},
            {**alert, "kind": "alert.resolved", "severity": "info", "time": at(40)},
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", default="psf/black")
    parser.add_argument("--out", type=Path, default=ROOT.parents[1] / "demo" / "black_incident.json")
    args = parser.parse_args()
    github = GitHubDataSource()
    branch = github.default_branch(args.repository)
    commit, files = pick_commit(github, args.repository, branch)
    payload = build(args.repository, commit, files)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {args.out}")
    print(payload["_about"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
