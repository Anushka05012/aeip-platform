# Demo: logs from many tools, one verdict

This demo shows AEIP collecting data from the tools around a real service and explaining, with evidence,
what broke production and why. Everything runs on the laptop; the data is real (nothing is typed in by hand).

The service is **PayFlow** (`Anushka05012/payflow-demo`). Its repository contains a production-like stack:

| Tool | What it produces | How it reaches AEIP |
|---|---|---|
| **GitHub Actions** | test runs, migrations against a PostgreSQL service container, staging deploys | read when the repository is analysed |
| **Deploy script** (`ops/deploy.py`) | which commit went live and when, plus rollbacks | `POST /api/events` (deploy events) |
| **PostgreSQL 16** | lock waits, lock timeouts, slow statements | Grafana Alloy → **Grafana Loki** → AEIP's Loki connector (pull) |
| **PayFlow API** | JSON error logs with Python stack traces | Grafana Alloy → **Grafana Loki** → AEIP's Loki connector (pull) |
| **Prometheus + Alertmanager** | firing and resolved alerts | Alertmanager webhook → `/api/events/alertmanager` |
| **Grafana** | the same logs and metrics, for people | used only to cross-check AEIP on screen |

PayFlow's `docs/operations.md` describes the stack itself.

## The story the data tells

**CI (GitHub Actions)**, one run per commit:

| Commit | CI result | What AEIP should say |
|---|---|---|
| `fix: correct the pytest-timeout package name` | tests fail: `test_discount_code_is_applied` | **not** caused by this commit (it only touched `requirements-dev.txt`); the bug came from the earlier `refactor: simplify discount code lookup` |
| `fix: accept discount codes in any case` | green | the fix |
| `feat: store payments in PostgreSQL behind an HTTP API` | green | |
| `ci: run migrations and database tests against PostgreSQL` | green, with a new **database** job | |
| `ops: production-like stack ...` | green | |
| `feat: record gateway fees on every payment` | **database** job fails: `column "amount" does not exist` in `migrations/0002_payment_fees.sql` | caused by this commit, file named |
| `fix: backfill fees from the amount_paise column` | green | |
| `feat: settle every payment in INR at the day's exchange rate` | **green** (the bug is not covered by tests) | |
| `ops: incident scenario for the AEIP demo` | green | |

**Production (local stack)**, two incidents:

1. **Database incident.** Releasing the fees fix runs migration `0002_payment_fees`. It adds a column and
   backfills 4 million payments inside one transaction, which holds an exclusive lock on `payments` for
   about a minute. PostgreSQL logs `canceling statement due to lock timeout`, the API returns 503, and both
   alerts fire. CI could not catch it: its database is empty.
   **Expected verdict:** #1 *migration started: 0002_payment_fees*, "likely". Evidence: it started under a
   minute before the first error, on the database that raised the errors, and the errors stopped when it
   finished. The next steps say to run long schema changes online.
2. **Deploy incident** (50+ minutes later). Releasing the INR settlement commit makes about 20% of payments
   (GBP and SGD) fail with `KeyError` in `src/payflow/service.py`. The payment error alert fires, and the
   release is rolled back 7 minutes later.
   **Expected verdict:** #1 *Deploy of <sha> to production (payflow-api)*, "likely". Evidence: it changed
   `src/payflow/service.py`, which appears in the stack traces of every error; it went live just before the
   first error; and the errors stopped after the rollback.

## Before the demo (once, about 1.5 hours including waiting)

**1. Push PayFlow's commits one at a time**, so each one gets its own CI run. In PowerShell, from the
PayFlow folder (`C:\Users\agbha\OneDrive\Desktop\payflow-demo`):

```powershell
git log --reverse --format=%H origin/main..main | ForEach-Object { git push origin "${_}:refs/heads/main"; Start-Sleep 150 }
```

Check https://github.com/Anushka05012/payflow-demo/actions: the results should match the table above.

**2. Start AEIP from this branch** (the Loki and incident changes are needed). Run it either natively
(`python scripts/serve.py` in `services/llm-service`) or with `docker compose up --build`. Then analyse
`Anushka05012/payflow-demo` on the Repositories page, so AEIP has the new commits and CI runs.

**3. Run the production story**, from the PayFlow folder. Docker Desktop must be running.

```powershell
python ops/scenario.py setup             # stack up, baseline release, 4M payments (3 min)
python ops/scenario.py db-incident       # database incident (6 min)
# wait at least 50 minutes, so AEIP sees two incidents
python ops/scenario.py deploy-incident   # bad release, alert, rollback (12 min)
```

Or run `python ops/scenario.py all`, which does all of it in about 70 minutes.

If AEIP's API is not on port 8001, set `$env:AEIP_API_URL` before running, and change the URL in PayFlow's
`ops/alertmanager/alertmanager.yml`.

**4. Connect Loki in AEIP.** Integrations (with PayFlow as the active repository) → **Grafana Loki** →
Connect:
- Base URL: `http://localhost:3110` if AEIP runs natively, or `http://host.docker.internal:3110` if AEIP
  runs in Docker
- LogQL query: `{service=~"payflow-.+"}`

Then click **Pull now**. The first pull reads the last 7 days. Each stream's `aeip_source` label tells AEIP
which lines are database logs and which are app logs.

## During the demo

1. **Integrations page.** AEIP found the tools from PayFlow's own files: GitHub Actions, Grafana Loki,
   Prometheus Alertmanager, Grafana, PostgreSQL. It also shows the events each one has sent. Say: *"Nobody
   configured this list; AEIP read the repository."*
2. **CI failures.** Open the two red runs: the migration typo (caused by the change, file named) and the
   discount test (not caused by the change). Optionally open the GitHub Actions log next to it.
3. **Incidents.** Two incidents from four sources (database, app, alert, deploy).
   - Database incident: point at the migration as #1, and at the evidence lines.
   - Deploy incident: point at the deploy as #1, `src/payflow/service.py` in the stack traces, and the
     rollback as recovery. Open the timeline: deploy → errors → alert → rollback → resolved.
4. **Cross-check in Grafana** (http://localhost:3300, Explore → Loki, `{service="payflow-db"} |= "lock timeout"`)
   to show these are the raw logs AEIP read.
5. Optional, live: run `python ops/scenario.py deploy-incident` again during the demo (12 minutes).
   Then click **Pull now** to show a fresh incident arriving. It merges with the earlier deploy incident if
   that one ended less than 45 minutes before.

## Reset

- PayFlow stack: `python ops/scenario.py reset` (deletes Postgres, Loki and Prometheus data).
- AEIP's stored events for PayFlow: delete `data/cache/events/anushka05012__payflow-demo.jsonl` and
  `data/cache/connectors/anushka05012__payflow-demo.json` in `services/llm-service` (in Docker, the same
  paths under `/app/data/cache`), then restart AEIP.
