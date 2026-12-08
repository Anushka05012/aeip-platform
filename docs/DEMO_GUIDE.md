# AEIP: final demo guide

This guide is for whoever presents AEIP. It covers the pitch, the system design, a timed demo script, every card
on the dashboard, the backend, how the jury can check each answer against a real public repository, and the
questions the jury is likely to ask.

---

## 0. Before the demo (do this the day before)

| # | Task | Why |
|---|---|---|
| 1 | **Run the latest code:** `git pull origin development`. Every feature (Change guard, VS Code extension, Integrations) is merged there. | One build that has every feature. |
| 2 | Rebuild: `docker compose up --build` (port 3100). Or run without Docker: README, option B (port 3000). | An old container has no `/guard` or `/integrations` page. |
| 3 | Put `GITHUB_TOKEN` (and, if you want AI-written text, `GROQ_API_KEY`) in `services/llm-service/.env` (or `.env.docker`). | 5,000 GitHub calls/hour, full CI logs. Groq is optional: everything works without it. |
| 4 | **Analyse the two live repositories in advance:** `Anushka05012/payflow-demo` and `psf/black` (Repositories page). | The first analysis of black takes a few minutes, because it reads 5 years of git history. Later opens come from the cache and are instant. |
| 4a | **Refresh the black incident file** after analysing black: `cd services/llm-service`, then `python scripts/make_demo_incident.py`. It rewrites `demo/black_incident.json` around the newest black commit that changed a source file. Note the expected commit it prints. | AEIP only looks at black's last 40 commits, and black moves every day (Act 4, step 8). |
| 4b | `git clone https://github.com/psf/black` somewhere outside this repository. | You check AEIP's numbers with `git log`, and you edit a file in it for the VS Code act. |
| 5 | Build and install the VS Code extension (`cd vscode-extension && npm install && npm run package`, then Install from VSIX). Set `aeip.url` to the dashboard URL (for example `http://localhost:3100` with Docker). | Act 5 of the demo. |
| 6 | Open these tabs: dashboard, `https://github.com/Anushka05012/payflow-demo/actions`, `https://github.com/psf/black/actions`, `https://github.com/psf/black/pull/5703`, the black commit printed in step 4a, `docs/EVALUATION.md`. | You will switch to them to show that the answers match GitHub. |
| 7 | Have a fallback: if Wi-Fi fails, the demo repository `acme/payments-api` works fully offline. | Nothing in Acts 1 and 2 needs the internet. |

> Port note: on this laptop, port 3000 is used by another app (in WSL). With Docker, AEIP runs on **3100**.

---

## 1. The pitch (about 60 seconds)

**Problem.** When production breaks, the first question is *"what changed?"* The answer is spread over five
tools: the repository, CI, the deploy platform, application logs and the database. Engineers jump between
dashboards and line up timestamps by hand while customers are affected. In addition, many CI failures are not
caused by the code at all (flaky tests, network outages, rate limits), yet developers still dig through their
own commits.

**What AEIP does.** It connects these tools and answers with evidence:

1. **Incidents:** groups production errors from every tool on one timeline and ranks the change that most
   likely caused them. On 300 test incidents it names the right change first 84% of the time; "blame the most
   recent change" gets 63%.
2. **CI failures:** decides whether a failed build was caused by its commit, by flakiness or by
   infrastructure. It gives a confidence and the evidence.
3. **Change risk:** shows which files are most likely to break and why. It also **learns from what broke this
   repository before**.
4. **Change guard:** before a merge, it reports what the change could break, who should review it and how
   to roll it back. It works in the dashboard, in CI and inside VS Code.
5. **Delivery health:** all four DORA metrics.
6. **Ask the codebase:** answers plain-English questions, with sources. It uses a local embedding model, so
   code never leaves your machine.

**What is new (the research contribution).** AEIP closes a loop that existing tools leave open. When an
engineer confirms an incident's cause with one click, the files in that change become **production-grounded
training labels**. A **per-repository** risk model learns from them and from past bug fixes. Its
probabilities are **calibrated** and shown next to its own track record. Everything runs on a CPU, every
score is explainable, and everything was **evaluated on public data**.

**Design principles to state:** explainable by design (every score is a sum of visible signals); the LLM
only rewrites evidence the rules found; AEIP **never changes anything automatically**; secrets are redacted;
access uses sign-in, roles and an audit log.

---

## 2. Architecture and data flow

```
             ┌────────────────────────── Sources ──────────────────────────┐
             │ GitHub: commits, PRs, Actions runs + logs, source zip, git    │
             │ Deploys: Vercel, Render, Netlify, Heroku, GitLab, Argo CD ... │
             │ Errors: Sentry, Rollbar, Bugsnag · logs: Loki, Elasticsearch  │
             │ Alerts: PagerDuty, Opsgenie, Datadog, Grafana, CloudWatch ... │
             │ Flags/infra: LaunchDarkly, Unleash, Terraform · Jira, Linear  │
             │ (34 tools in all: docs/INTEGRATIONS.md)                       │
             └───────────────┬───────────────────────────┬──────────────────┘
                             │ REST pull (17 connectors) │ webhooks (27 formats) / POST /api/events
                             ▼                           ▼
  ┌────────────────────────────────────────────────────────────────────────────┐
  │ Intelligence service (Python, port 8001)  services/llm-service/src         │
  │  github_source  → RepositorySnapshot (commits, runs, PRs, documents)       │
  │  git_history    → 5 years of history via a bare read-only git clone        │
  │  events + tool_adapters → one OpsEvent shape for every tool, redacted      │
  │  tool_detection → which tools the repo uses · connectors → pull their APIs │
  │  chunker + embeddings (bge-small, local) + vector_store (pgvector/SQLite)  │
  │  risk_engine    → fixed 0–100 score from 6 signals                         │
  │  learned_risk   → per-repo logistic model + backtest track record          │
  │  dora · flaky · failure_analysis · incidents · feedback · change_guard     │
  │  rag + assistant (+ optional Groq LLM, which only rewrites evidence)       │
  │  web_api        → REST API, checks the service token and role, audit log   │
  └────────────────────────────────────────────────────────────────────────────┘
                             ▲  X-AEIP-Service-Token + user + role
  ┌──────────────────────────┴─────────────────────────────────────────────────┐
  │ Dashboard (Next.js, port 3000/3100) frontend/                              │
  │  pages · GitHub OAuth sign-in · roles · /api/aeip proxy (backend-for-frontend) │
  └──────────────────────────▲─────────────────────────────────────────────────┘
            browser ─────────┘          VS Code extension ──┘ (GitHub token)

  Ingestion service (Express + Prisma, port 4000) ingestion/ → PostgreSQL (Supabase or Docker)
  stores commits/PRs and receives GitHub webhooks (HMAC signature checked)
  CI job: scripts/change_guard.py posts the change-guard report on every pull request
```

**The flow when you click Analyse** (shown live as a terminal log on the Repositories page):

1. **Connect to GitHub:** resolve `owner/repo` and follow renames.
2. **Commits and churn:** last 40 commits with files, lines added and removed, and complexity added
   (count of `if/for/while…` in the diff).
3. **CI runs:** last 60 GitHub Actions runs (status, branch, trigger, attempt number).
4. **Pull requests:** last 50.
5. **Source and chunking:** download the repository zip and split code and docs into overlapping chunks.
6. **Save to database:** commits and PRs go to PostgreSQL through the ingestion service. If that service is
   down, this step is skipped and the analysis still works.
7. **Embeddings:** each chunk is embedded locally (`bge-small-en-v1.5`) into a vector index.
8. **Risk scoring:** every production source file changed in the window gets a 0–100 score.
9. **DORA metrics.**
10. **Git history:** a bare read-only clone gives 5 years of commits for learning.
11. **Risk learning:** fit the per-repository model, backtest it, and report "in use" or "learning N of 50".

---

## 3. The demo script (15–20 minutes)

### Act 1: Overview on the demo repository (3 min, offline)
Open the dashboard. The top bar shows **Repository acme/payments-api (demo data)** and a green dot with
**API online · offline mode** (or "Groq LLM" if a key is set).
Say: *"This is a bundled payments service, so the demo works without the internet."* Then walk through the
cards (section 4.1). The key moment is when you hover the risk score of `src/payment_service.py` (73) and show
that it is exactly **18 + 25 + 15 + 15**: nothing is hidden.

### Act 2: Incidents (4 min, the strongest part)
1. Click **Incidents**. Two incidents were found from deploy, app, database and alert events.
2. Open **"Payment error rate above 5%"** (57 min). Show:
   - **Summary**, then the **ranked root cause**: #1 *Deploy of a6 to production (payments-api)*, labelled
     *strong evidence*. Read the evidence bullets aloud: it went live N minutes before the first error; it
     changed `payment_service.py`, which appears in the stack traces; the errors stopped after the rollback.
   - The **signal percentages** under each candidate: stack-trace files 35%, timing 25%, recovery 15%, type
     10%, service 8%, risk 7%.
   - The **timeline across tools**: commit → CI → deploy (marked *suspected cause*) → errors ×N → alert
     → rollback → resolved.
3. Open **"Payments DB p95 latency above 2s"**. The cause is the **migration** `0042 CREATE INDEX`: the
   database errors started after it began and stopped when it finished. Say: *"This one is not a code deploy.
   AEIP ranks migrations and config changes too."*
4. Click **"This was the cause"**. The message says that N files were labelled as having broken production.
   Say: *"This is the learning loop. That label now trains the risk model for this repository."* The
   **track record** line at the top updates to "top suggestion confirmed in 1 of 1".
5. Optional, with Groq: click **AI summary**. The LLM rewrites only the evidence shown.

### Act 3: CI failures on PayFlow, where the answers are known (4 min)
Repositories → open `Anushka05012/payflow-demo` → **CI failures**. This repository was scripted so that
**every failure has a known cause** (`demo/README.md`). Click **Explain** on each one and compare:

| Commit | Expected (planned when the repo was built) | AEIP's verdict (cached run) | Check it on GitHub |
|---|---|---|---|
| `refactor: extract retry loop from payment flow` | caused by the change (`KeyError` in `service.py`) | **Caused by the change**, test failure, ~0.89; `src/payflow/service.py` marked *in error output* | [run 36105788838](https://github.com/Anushka05012/payflow-demo/actions/runs/36105788838) |
| `chore: deploy to the new container registry` | caused by the change: a network error, but right after a config change | **Caused by the change**, infrastructure, 0.75 ("misconfiguration introduced by the change") | [run 36105816115](https://github.com/Anushka05012/payflow-demo/actions/runs/36105816115) |
| `docs: add on-call notes to the runbook` (docs only) | **not** caused by the change (sandbox timeout) | **Not caused by the change**, infrastructure, ~0.88 | [run 36107635031](https://github.com/Anushka05012/payflow-demo/actions/runs/36107635031) |
| `feat: support partial refunds` (open PR) | caused by the change, linked to the PR | **Caused by the change**, ~0.90; `refunds.py` + `test_refunds.py` in the error output; PR shown | [run 36105893316](https://github.com/Anushka05012/payflow-demo/actions/runs/36105893316) |
| `refactor: simplify discount code lookup` | caused by the change | **Caused by the change**, ~0.89; `orders.py` in the error output | [run 36218288358](https://github.com/Anushka05012/payflow-demo/actions/runs/36218288358) |

The punchline is row 3: *"A developer who changed only documentation would waste time on this failure. AEIP
says it is not their fault, and why."* Point at **Why (rule-based signals)** and **Error output (secrets
redacted)**.

### Act 4: A real, large, public repository: `psf/black` (8–10 min)
Why black: Python's standard code formatter, about 42,000 stars, years of history, hundreds of failed
`main`-branch CI runs on GitHub. Everything AEIP says about it can be checked on GitHub, or with `git` in a
clone, by anyone (section 6). Make `psf/black` the active repository (Repositories → Open).

1. **Analysis (Repositories).** Show the pipeline log of the black analysis: commits, CI runs, PRs, chunks
   embedded, "Git history: N commits from the last 5 years", "Risk learning: in use".
   *Check:* the commit, run and PR counts against GitHub; the history count with
   `git log --since="5 years ago" --oneline | wc -l`.
2. **Overview.** Live DORA metrics, CI runs per day, real failing CI runs, riskiest files.
   *Check:* GitHub → Actions → filter `branch:main event:push`, same dates: count runs (frequency) and
   failed ÷ total (change failure rate).
3. **Change risk.** Hover one risk bar: the score is the sum of its signals. The **"Learned from this
   repository"** panel shows **in use**, trained on years of history. Show the **track record table** ("when
   AEIP said 20–40%, X% actually broke") and say: *"This is the calibration result. When AEIP says 30%, it
   means 30%."* Show the learned weights (for example *past bug fixes +0.xx*).
   *Check:* a file's *Changes* and *Lines churned* with `git log --since=<window start> --numstat --format= -- <file>`.
4. **CI failures.** Click **Explain** on two failed runs, ideally a test failure and a network/infrastructure
   one. Show the verdict, **Why (rule-based signals)** and **Error output**.
   *Check:* open the run on GitHub: the failing step and error lines must be the same. A **flaky** badge must
   match "Attempt #2" or a green run on the same commit.
5. **Change guard.** Enter PR **5703** (*Fix --line-ranges inserting blank lines in async statements with
   # fmt: skip headers*, 4 files). Walk through: risk level, *What could break*, *Before merging*,
   **Suggested reviewers**, **rollback plan**, and the file table (tests *updated / not updated*).
   *Check:* the PR's *Files changed* tab (same 4 files); reviewers against
   `git shortlog -sn --since="1 year ago" -- <files>`.
6. **Ask the codebase.** Ask *"Where is the --line-ranges option handled?"* or *"How does black decide
   where to split long lines?"* Each answer lists its sources.
   *Check:* open each cited file on GitHub; the answer must be in it.
7. **Integrations.** The page reads black's own files and finds **GitHub Actions** (*receiving data*: read
   with the analysis; evidence: the workflow files) and **GitHub Deployments** (*not connected*; evidence:
   `.github/workflows/pypi_upload.yml mentions environment:`). Click **Show the other supported tools**, open
   **Sentry**: the token shows *SENTRY_AUTH_TOKEN missing*. Say: *"Tokens live only in the server's .env;
   nobody types them into a web page and AEIP never stores them."* Then send a live webhook from a terminal:
   ```
   curl -X POST -H "Content-Type: application/json" "http://localhost:8001/api/events/pagerduty?repository=psf/black" -d "{\"event\":{\"event_type\":\"incident.triggered\",\"occurred_at\":\"2026-12-10T10:00:00Z\",\"data\":{\"id\":\"DEMO1\",\"title\":\"Formatter API error rate high\",\"urgency\":\"high\",\"service\":{\"summary\":\"black-api\"}}}}"
   ```
   (Docker publishes the API on 127.0.0.1:8001 too. If `AEIP_INGEST_KEY` is set, add `&key=<that key>`.)
   Refresh: **PagerDuty** moves to *receiving data · 1 event*.
   *Check:* `ls .github/workflows` in the clone (13 files); `pypi_upload.yml` contains `environment:`; the curl
   reply says `"added": 1`.
8. **Incident on black (simulated, say so).** Public repositories publish no production errors, so this
   incident is **simulated around a real commit**. From `services/llm-service`:
   ```
   python scripts/send_events.py --repository psf/black --events ../../demo/black_incident.json
   ```
   The file holds 7 errors whose stack traces go through the file a real recent commit changed, starting 25
   minutes after that commit, plus an alert that fires and resolves. Open **Incidents**: AEIP ranks that
   commit **#1 with strong evidence** ("went live 25 min before the first error"; "changed
   src/black/__init__.py, which appears in the stack traces of 7 errors"), above the other real commits of that
   day. Click **This was the cause**, then go to **Change guard**, enter that file, and show *"was the confirmed
   cause of 1 incident"*: the learning loop, end to end.
   *Check:* the expected commit is in the file's `expected` field and in its `_about` line; open
   `https://github.com/psf/black/commit/<sha>` and see that it touched the file. Say: *"The accuracy number for
   incidents is the 300-incident benchmark (84.3% vs 63.0%), not this one example."*

### Act 5: Shift left: VS Code and CI (2 min)
1. In VS Code, open the black clone (or PayFlow), create a branch and edit `src/black/linegen.py` without
   touching `tests/`. The status bar shows
   **AEIP: high risk**. The Problems panel shows a warning per risky file, for example "migration: a redeploy
   will not undo it" or "tests not updated". Click it to open the full report beside the code.
2. Show `.github/workflows/ci.yml` → job **Change guard (report only)**. Every PR gets the report in the
   GitHub job summary, using plain Python and no server.

### Act 6: Evidence (2 min)
Open `docs/EVALUATION.md` and show the summary table (section 7 below). Say: *"Every number is reproducible
with `python scripts/evaluate.py`. Where a result was mixed, we report it as mixed."*

---

## 4. Every page and every card

Notation: **Shows** = what is on screen; **Computed** = how the backend computes it; **Code** = where;
**Verify** = how to check it independently.

### Top bar and sidebar (every page)
- **Repository … (demo data) · Change:** the active repository. It is stored in the browser (`localStorage`),
  and every page shows data for it. *Change* goes to Repositories.
- **Green/red dot · "API online · Groq LLM / offline mode":** calls `GET /health` on the intelligence
  service. *Offline mode* means no Groq key, so rule-based text is used.
- **Light/Dark** theme toggle.
- **"Login off (local dev)"** or **avatar · login · ROLE · Sign out:** GitHub OAuth session with role
  viewer/member/admin. (`frontend/src/components/layout/Topbar.tsx`)
- **Sidebar:** Workspace (Overview, Repositories, Integrations) · Investigate (Incidents, Change risk, Change
  guard, CI failures, Ask the codebase).

### 4.1 Overview (`/`): `frontend/src/app/page.tsx`, data from `GET /api/intelligence/demo` (`web_api.py overview()`)
Header: repository · source (*demo fixture* or *GitHub (live)*) · indexed chunks · window (7 days for the
demo; for live repositories 30 days for DORA, and up to 365 days to cover every fetched commit for risk).

**The stat strip (5 tiles)**, built in `services/llm-service/src/dora.py` and `web_api.py`:

| Tile | Meaning | Formula | Demo value | Why that value |
|---|---|---|---|---|
| **Deployment frequency** | How often you release | push-triggered default-branch CI runs in the window ÷ days × 7 | **4.0 /week** | 4 runs in 7 days |
| **Lead time for changes** | Commit to running in production | average (successful run time − commit author time) | **28.83 h** | average over the successful runs |
| **Change failure rate** | Share of releases that fail | failed runs ÷ all runs | **50 %** | 2 of 4 runs failed |
| **Time to restore** | How fast you recover | median over failure streaks of (first failure → next success of the **same workflow**) | **48 h** | 1 recovery; 1 workflow (Deploy) still failing |
| **Highest file risk** | Riskiest file now | top fixed risk score | **73 /100, high, payment_service.py** | see the risk formula |

The first four are the **DORA metrics** (Google's DevOps Research and Assessment). Grouping by workflow
matters: a passing lint job does not "restore" a failing deploy job.

**Recent incidents** (shown only if events exist): the 3 newest incidents with status (ongoing/resolved),
start time (UTC), duration and the top cause with its evidence strength. Clicking one opens it on Incidents.

**CI runs per day** (bar chart, `DeployChart.tsx`): default-branch, push-triggered runs per day in the
window (the same runs DORA counts). Demo: one each on Sep 11, 12, 14 and 15.

**Riskiest files** (`RiskList.tsx`): the top 6 files with their 0–100 bar. *All files* goes to Change risk.

**Recent CI failures** (`FailuresFeed.tsx`): workflow · commit message · short SHA · branch · relative time.
The **flaky** badge means the same workflow passed on that exact commit. *Investigate* goes to CI failures.

**Risk summary:** one paragraph built from the riskiest file's reasons plus the code retrieved about it (RAG).
Without Groq it is a fixed template ("…is high risk (73/100): 6 changes…; review and test… Evidence: …").
With Groq the LLM rewrites it from the same facts, at temperature 0.1, and is told not to invent anything
(`risk_summary.py`).

### 4.2 Repositories (`/repositories`)
- **Analyse a GitHub repository:** `owner/repo` or a URL. Needs the member role. While it runs, the 9-step
  list is paced on the client. When it finishes, a **terminal-style pipeline log** shows every real stage with
  its duration and detail (for example "312 chunks embedded · bge-small · pgvector", "Git history: 4,1xx
  commits from the last 5 years", "Risk learning: in use…").
- Buttons: **Open overview / Investigate failures / Ask the codebase**.
- **Analysed repositories** table: commits · CI runs · pull requests · chunks (indexed pieces of code and docs)
  · scored files · **Database** (*stored 40c · 50pr* when PostgreSQL via the ingestion service has them;
  *unavailable* if that service is down) · analysed time · **Open / View / Re-fetch**.

### 4.3 Incidents (`/incidents`): `incidents.py`, `events.py`, `feedback.py`
- **Header:** event counts per connected source (demo: `deploy 3 · database 10 · alert 4 · app 21`).
- **Track record line:** how often AEIP's top suggestion was the cause engineers confirmed, in this
  repository, overall and per evidence label. This is AEIP's calibration measured on real reviews.
- **Incident list:** each incident has its status dot, title, start, duration, signal count, services and
  top cause.
- **How incidents are formed:** error-level events (app, database, alert, infra, failed deploys) are put on
  one UTC timeline. A quiet gap of **45 minutes** separates two incidents. Repeats of the same error
  (same *fingerprint*: the message with numbers and IDs removed) collapse into "×N".
- **Detail panel:**
  - Badges: status, severity, time range, duration, "N signals, M distinct", affected
    services, the tools the signals came from.
  - **Summary:** a fixed template, or Groq if you click **AI summary** (member role).
  - **Likely root cause, ranked:** every change that went live in the **24 h** before the first error (a
    deploy with the exact commits it shipped, a migration, a config/flag change, or a commit if there are no
    deploy events). The score is a weighted sum:
    `0.35 stack-trace files + 0.25 timing + 0.15 recovery + 0.10 type fit + 0.08 service + 0.07 risk`.
    - *timing* = e^(−minutes before first error / 90)
    - *files* = the share of error traces that contain a file this change touched
    - *recovery* = 1 if errors stopped within 20 minutes of rolling this change back (or of the migration
      finishing)
    - *type fit* = 1 for a migration followed by database errors, 0.6 for config, 0.5 for a deploy followed by
      app errors
    - *service* = 1 if the change was to a service that raised errors
    - *risk* = the highest AEIP risk score among its files ÷ 100

    Labels: **strong evidence** (≥ 0.5), **some evidence** (≥ 0.3), **limited evidence**. The commits it
    shipped are listed by short SHA.
  - **This was the cause / Not it** (member role): saved per repository (`feedback.py`). A confirmation turns
    the change's files into training labels for the learned risk model.
  - **Suggested next steps:** for example roll back or revert the SHAs, review the implicated files, add a
    reproducing test; for migrations, `CREATE INDEX CONCURRENTLY`; connection-pool advice. These are
    suggestions only: AEIP never acts.
  - **Timeline across tools (UTC):** Code / CI / Deploy / App / Database / Alert / Infra rows, each with a
    label and a coloured dot (colour is never the only cue). The suspected change is outlined and marked
    *suspected cause*.
- **Where events come from:** webhooks in 27 formats (`POST /api/events/<format>`), 17 pull connectors, raw
  logs and the generic JSON format: see the Integrations page (4.8) and `docs/INTEGRATIONS.md`. Webhooks need
  the admin role or the ingest token. The demo loads `data/demo_events.json`. To demo live ingestion:
  `python scripts/send_events.py`. For black: `demo/black_incident.json` (Act 4, step 8).

### 4.4 Change risk (`/risk`): `risk_engine.py`, `learned_risk.py`
- **Summary:** the same paragraph as on Overview.
- **Learned from this repository:** badge **in use** or **learning**.
  - Message such as "Learning: 0 of 50 labelled files; the history is too short…" (demo) or "in use"
    (black).
  - *Trained on N commits (git history)*.
  - Label counts: **bug-fix labels** (files a bug-fix commit touched within 90 days after a change) and
    **incident labels** (files in changes confirmed as an incident's cause).
  - **Track record:** "N past predictions replayed, each made only with what was known at the time". This is
    a table of *AEIP said 0–20% / 20–40% / …* against *actually broke*. It is a backtest on the repository's
    own history, and it never uses the future.
  - **Weights:** the learned correction per signal (red = raises risk, green = lowers it).
- **Scored files** table, one row per production file changed in the window:
  - **Risk score:** bar from 0 to 100. Hover it for the per-signal breakdown.
  - **Learned:** the model's probability that the file needs a bug fix within 90 days (shown only when the
    model is active). Hover it for its drivers and track record.
  - **Level:** high ≥ 70, medium ≥ 40, otherwise low.
  - **Changes, Lines churned, Complexity Δ:** raw signals.
  - **Tests:** *none* (no matching test file), or "X% of changes" also changed a test.
  - **Used by:** how many other files import it (blast radius).
  - **Deps:** changed in the same commit as a dependency manifest or lockfile.
- **The fixed formula** (also printed in the page footer):

  | Signal | Max points | Rule |
  |---|---|---|
  | Change frequency | 30 | changes ÷ 10, capped at 1 |
  | Lines churned | 25 | lines ÷ 500, capped at 1 |
  | Complexity growth | 15 | branches added ÷ 50, capped at 1 |
  | Test gap | 15 | 15 with no test file; otherwise 7 × (1 − share of changes that touched tests) |
  | Blast radius | 10 | importing files ÷ 10, capped at 1 |
  | Dependency update | 5 | changed alongside a manifest or lockfile |

  Worked example (demo): `payment_service.py`: 6 changes → 18; 940 lines → 25 (capped); +61 complexity → 15
  (capped); no test file → 15; nobody imports it → 0; no dependency update → 0. **Total 73, high.**
- **The learned model:** logistic regression, one per repository, written in pure Python and fitted with
  Newton's method. Its features are the 6 signals plus past bug fixes and past incidents. It is **anchored on
  the fixed score**: the fixed score is an unpenalised input, and the other weights get L2 = 20, so with few
  labels it behaves like the fixed score. It is used only from **50 labelled files**: below that it was not
  reliably better in our evaluation.

### 4.5 Change guard (`/guard`): `change_guard.py`, `POST /api/changes/assess`
- **Input:** a PR number (fetched from GitHub), or a list of changed files, one per line. On the demo
  repository, **Try the example change** loads `payment_service.py, routes.py, tests/test_routes.py, a
  migration, requirements.txt, deploy.yml`. Links like `/guard?pr=42` can be shared.
- **Report:**
  - **Level badge** (high/medium/low), file count, +additions −deletions, author, state.
  - **What could break:** findings, for example "src/payment_service.py was the confirmed cause of 1
    incident", "high learned chance…", "migration: a redeploy does not undo it", "code changed without its
    tests".
  - **Before merging:** a checklist.
  - **Suggested reviewers:** the people with the most commits to these files in the last 365 days.
  - **If it goes wrong: rollback plan:** the last good release, then what a revert does **not** undo
    (migrations, dependency changes, configuration).
  - **Files** table: kind (code/test/migration/dependency/config/docs/data), risk score with this change
    included, learned %, tests (*updated / other tests / not updated / none*), incidents (*caused N* plus links
    to incidents that suspect it).
- It only reports: it never comments on, blocks or changes a PR. The same logic runs in CI
  (`scripts/change_guard.py`, which writes the GitHub job summary) and in VS Code.

### 4.6 CI failures (`/failures`): `failure_analysis.py`, `flaky.py`
- **Flaky workflows:** a workflow is **flaky** when there is proof: it failed and passed on the same commit,
  or it passed on a re-run (`run_attempt > 1`). It is **suspected** when its results keep alternating (at
  least 4 runs, at least 2 failures, flip rate ≥ 50%) without proof.
- **Failed runs** table plus **Explain** (member role). While the analysis runs, the steps are shown: fetch
  failed jobs and logs → match errors to changed files → retrieve related code → LLM verdict.
- **Report:**
  - **Verdict badge:** *Caused by the code change* / *Not caused by the code change* / *Inconclusive*;
    **category** (test failure, build/compile, lint/type check, dependency/install, infrastructure/flaky,
    environment/setup, docker/container); **Confidence %**.
  - Commit SHA and message; **pull request** if the run built a PR branch.
  - **Low confidence notice** when confidence is below 0.6 or the verdict is uncertain: a person should
    confirm it.
  - **Explanation** (template, or Groq).
  - **Suggested next steps.**
  - **Why (rule-based signals):** the evidence list.
  - **Files changed by this commit:** red with *in error output* when the log mentions the file; the file's
    risk score.
  - **Error output (…, secrets redacted):** at most 40 lines, taken from the **failing step**, with tokens,
    AWS keys, passwords and URL credentials masked.
  - **Related code:** files found by RAG.
- **Decision rules** (in order, `correlate()`):
  1. It passed on the same commit → unrelated (0.75), or uncertain if the error names a changed file.
  2. The error names a changed file → related (0.85).
  3. A dependency install failed after a dependency file changed → related (0.75).
  4. An infra, environment or docker error after a config change → related (0.65) (misconfiguration).
  5. An infra error otherwise → unrelated (0.8 if the commit changed docs only).
  6. A scheduled run → unrelated (0.7).
  7. No commit or no log → uncertain (0.35).
  8. Docs-only commit → unrelated (0.55).
  9. A test, build or lint failure with source changes → related (0.6).
  10. Otherwise → uncertain (0.4).

  With Groq, the LLM gets the same evidence (log and code marked as untrusted data). If it agrees with the
  rules, the confidence is averaged. If it disagrees, the confidence is capped at 0.55 and a note says so.
- Results are cached per run. **Re-analyse** forces a fresh analysis.

### 4.7 Ask the codebase (`/assistant`): `rag.py`, `assistant.py`, `embeddings.py`, `chunker.py`
- Three suggested questions, a free-text box, and answers with a numbered **source list** (file + relevance
  score).
- **Retrieval:** hybrid score = 0.55 × semantic similarity (local `bge-small-en-v1.5` vectors in
  pgvector/SQLite) + 0.30 × keyword overlap + 0.15 × file-path match. Questions about history ("why did CI
  fail") also pull commit and CI history documents.
- **Answer:** with Groq, it is written **only from the excerpts** and cites file paths, and instructions found
  inside the code are ignored (prompt-injection guard). Without Groq, an extractive answer shows the best
  excerpts plus their risk.
- Deep link: `/assistant?q=...`.

### 4.8 Integrations (`/integrations`): `tool_detection.py`, `tool_adapters.py`, `connectors.py`, `integrations.py`
- **Header line:** "N tools in use: X sending data, Y to connect", plus how many files were scanned, from
  which branch, and when. **Re-scan repository** (member) scans again; **Pull all now** (member) runs every
  configured connector.
- **How tools are found:** file names plus up to 40 small manifest files (package.json, requirements,
  pyproject, docker-compose, workflow files, alertmanager.yml, Terraform, Kubernetes YAML ...). Examples:
  `vercel.json` → Vercel; `@sentry/nextjs` in package.json → Sentry; `pagerduty_configs` → PagerDuty;
  `image: postgres` → PostgreSQL; issue keys like `PAY-12` in commit messages → Jira. Vendored folders
  (`node_modules`, `vendor`) are skipped. Nothing is executed.
- **In use in this repository:** one row per tool found or already sending data, with its status:
  - *receiving data* (green): events from it are stored (count and latest time), it is built in (GitHub), or
    its last pull worked;
  - *not connected* (amber): found in the files but no data yet;
  - *sync failed* (red): the last pull failed; the error says why, for example a missing variable.
  Each row shows **Found:** with the evidence, and **Connect / Details**.
- **Connect panel:** up to three ways, whichever the tool supports:
  - **Pull from the API:** the plain settings (organisation, project, base URL, query) and the list of
    environment variables the token is read from, each *set* or *missing*. **Connect** saves (admin),
    **Pull now** fetches (member), **Disconnect** removes. The first pull back-fills 7 days; later pulls start
    where the last one ended. `AEIP_SYNC_MINUTES` makes it automatic.
  - **Push with a webhook:** where to paste it in the tool, and the URL to copy (built from `AEIP_PUBLIC_URL`).
  - **Send logs:** a ready `curl` command (databases, Loki/Elasticsearch users).
- **Show the other N supported tools:** the full catalogue, grouped by category (CI/CD, deploys & hosting,
  infrastructure & flags, errors, monitoring & alerts, logs, databases, tickets).
- **What arrives is used by Incidents:** deploys and flag/Terraform changes become root-cause candidates;
  errors, alerts and Kubernetes warnings become signals; CI runs, commits and tickets add context.
- **Security:** tokens only from the service's `.env`, never typed, stored or returned; a repository may name
  another variable only with the tool's own prefix (`SENTRY_...`); tokens are dropped on a redirect to another
  host; connector settings need the admin role.

### 4.9 Login (`/login`)
GitHub OAuth. Roles come from `AEIP_ADMINS / AEIP_MEMBERS / AEIP_VIEWERS`:

| Role | Can |
|---|---|
| viewer | read |
| member | also analyse, explain, ask, give incident verdicts, run the change guard |
| admin | also send events, connect integrations |

---

## 5. Backend in detail

### Services
| Service | Tech | Port | Job |
|---|---|---|---|
| Intelligence API | Python 3.11+, standard-library HTTP server | 8001 | all analysis |
| Dashboard | Next.js (React, TypeScript, Tailwind, Recharts) | 3000 (3100 in Docker here) | UI, sign-in, proxy |
| Ingestion | Express + Prisma (TypeScript) | 4000 | webhooks (HMAC-verified), PostgreSQL storage |
| Database | PostgreSQL 16 + pgvector | 5432 | commits/PRs, vectors |

### API endpoints (`web_api.py`)
| Method | Path | Role | Purpose |
|---|---|---|---|
| GET | `/health` | none | status + LLM mode |
| GET | `/api/intelligence/demo?repository=` | viewer | everything on Overview and Change risk |
| GET | `/api/repositories` | viewer | analysed list |
| POST | `/api/repositories/analyze` | member | run the pipeline |
| POST | `/api/failures/explain` | member | CI verdict |
| POST | `/api/assistant` | member | ask the codebase |
| GET | `/api/incidents[?id=&ai=1]` | viewer (member for AI) | list or detail |
| POST | `/api/incidents/feedback` | member | confirm or reject a cause |
| GET | `/api/risk/model` | viewer | learned-model status |
| POST | `/api/changes/assess` | member | change guard |
| GET/POST | `/api/events[/adapter]` | admin or ingest token | operational events (27 webhook formats) |
| GET | `/api/integrations` | viewer | tools in use, connection state, webhook URLs |
| POST | `/api/integrations/detect` | member | re-scan the repository |
| POST | `/api/integrations/configure` | admin | save or remove a pull connector |
| POST | `/api/integrations/sync` | member | pull now |

### Security (call it "security by design")
- The browser never calls the API directly. The **backend-for-frontend** (`frontend/src/app/api/aeip`)
  checks the session and role, then forwards the call with `X-AEIP-Service-Token`. The API rejects any
  caller without that token (you saw: "This API only accepts calls from the AEIP dashboard") and checks
  the role again.
- **Audit log** of every action (`data/cache/audit.jsonl`).
- **Secret redaction** before anything is stored or sent to an LLM.
- **Prompt-injection guard:** repository text and logs are marked as untrusted data.
- **No automatic actions:** no rollbacks, no re-runs, no PR comments.
- **Webhook HMAC** signatures are checked (`ingestion/signature.ts`). The VS Code extension's GitHub token is
  checked with GitHub, and only a hash of it is cached for 5 minutes. The token itself is never stored.

### Quality
- **About 210 automated tests:** 188 Python tests (`services/llm-service/tests`, including one per webhook
  format and one per pull connector) plus TypeScript tests (auth/session, webhook signature, VS Code core).
- CI runs 5 jobs: Python tests, change guard, dashboard lint and build plus auth tests, VS Code extension
  tests, and an ingestion type check plus signature tests.
- Deployment: Docker Compose (one command), Render blueprint (`render.yaml`), Vercel + Supabase guide
  (`docs/DEPLOYMENT.md`).
- Energy measurements and SDG mapping: `docs/AEIP_Quality_and_SDG_Document.pdf`.

---

## 6. Cross-verifying the answers on real repositories

Use **two** repositories, because together they cover the two kinds of proof a jury wants.

### A. `Anushka05012/payflow-demo`: ground truth by construction
The causes were **written down before AEIP looked at them** (`demo/README.md`). The table in Act 3 shows that
AEIP's verdicts match on all 5 failures. Anyone can open each run on GitHub Actions and read the log.

### B. `psf/black`: a large, real, independent repository
**Why black, and not something huge like Kubernetes:** AEIP fetches the source zip (cap 80 MB), the latest
40 commits, 60 CI runs and 50 PRs through the API, plus 5 years of history through git. Black has a long real
history, active GitHub Actions with real failures (424 failed runs on `main` at the time of writing), and the
same repository is part of our published evaluation (EVALUATION.md sections 4 and 6). The jury can check both
the live product and the paper-style results on one repository. Backup repositories that are also in the
evaluation: `pallets/flask`, `encode/httpx`, `pallets/click`.

**How to check each card against black** (with a local clone: `git clone https://github.com/psf/black`):

| AEIP says | How to check it independently |
|---|---|
| Deployment frequency / CI runs per day | GitHub → Actions → filter `branch:main event:push`; count the runs in the same dates |
| Change failure rate | the same list: failed ÷ total |
| Lead time | for a run: the run time minus its commit's author date (`git show -s --format=%ai <sha>`) |
| Time to restore | per workflow: first red run → next green run of the same workflow |
| A file's *Changes* and *Lines churned* | `git log --since="<window start>" --numstat --format= -- <file>` |
| *Tests* column | does `tests/test_<module>.py` exist; did the same commits touch `tests/` |
| *Used by* (blast radius) | `git grep -l "import <module>\|from <module>"` |
| Learned model results | `python scripts/evaluate.py --repos <dir> --datasets <dir>` reproduces EVALUATION §6 (black: learned AUC 0.770 vs fixed 0.663) |
| CI failure verdict | open `https://github.com/psf/black/actions/runs/<id>`: the failing step and error lines AEIP shows must be the same |
| Flaky badge | GitHub shows "Attempt #2" or a green run on the same commit |
| Change guard on PR 5703 | the PR's *Files changed* tab (4 files); reviewers vs `git shortlog -sn --since="1 year ago" -- <files>`; whether tests changed |
| Ask the codebase | open each cited file and check that the answer is in it |
| Integrations: tools found | `ls .github/workflows` (13 files); `.github/workflows/pypi_upload.yml` contains `environment:` |
| Integrations: live webhook | the curl reply says `"added": 1`; the tool's row shows the event count |
| Simulated incident: top cause | the `expected.commit` in `demo/black_incident.json` is AEIP's #1; the commit on GitHub touched `expected.file` |

> Black's numbers change every day as new commits land. Do not put live black numbers on slides. Show them
> live and check them live.

### C. Incidents
Public repositories do not publish production telemetry, so incidents are demonstrated with the demo events
(the timeline and the planted cause are known), with a **simulated** incident on black built around a real
commit (`scripts/make_demo_incident.py`; every event is marked `simulated`), and measured on 300 generated
incidents with decoys (84.3% top-1 against a 63.0% baseline). Say this openly; it is listed under "Limits" in
the evaluation. Checked on 2026-12-08: the black file put commit `1ffeb27` first (score 0.63, strong evidence),
ahead of three other real commits (0.29, 0.11, 0.09).

---

## 7. Results to quote (from `docs/EVALUATION.md`, all reproducible)

| Question | AEIP | Baseline |
|---|---|---|
| Was a CI failure caused by its commit? (39 labelled cases) | **97.4% accuracy**, macro-F1 0.962, 0 harmful flips | 89.7% before the fixes the benchmark revealed |
| Which change caused the incident? (300 incidents with decoys) | **top-1 84.3%, top-3 98.3%** | "most recent change": 63.0% |
| Does Ask the codebase find the right file? (real `pallets/click`, 25 questions) | **Hit@5 80%** (semantic) | keyword 68%, random ≈7% |
| Does AEIP show why a real build failed? (public **LogChunks** dataset, 347 held-out real CI logs) | **83.6%** reason found | last 40 lines: 62.0%; old extractor 72.6% |
| Does the learned model rank risky files better? (8 real repos, 3 held out) | **AUC 0.737** with 50+ labels | fixed 0.647, change count 0.677 |
| Is the learned probability calibrated? (1,281 out-of-sample predictions) | **ECE 0.036** (near perfect) | isotonic recalibration gave no gain |

**Honest limits** (say these before the jury asks, because it builds trust):
- The verdict benchmark was also used to fix rules, so 97.4% is optimistic. A held-out set of real team
  failures is the next step.
- Incidents are synthetic, because public data has no production telemetry.
- On risk, simple change counts are a strong baseline (as in the literature). The learned model is used only
  where it was measured to help (50+ labels).

---

## 8. What was built (project timeline from git history)

1. Repository structure, Supabase and Prisma schema, GitHub connector, chunking, Groq client.
2. RAG engine, dashboard UI, dynamic repository ingestion.
3. Live GitHub analysis, CI failure intelligence, PostgreSQL integration.
4. PayFlow scripted demo repository; light/dark theme; failure-engine merge.
5. DORA time to restore (all 4 DORA metrics).
6. Flaky CI detection; tests, blast radius and dependency signals in risk.
7. Deploy, application, database and alert event ingestion; cross-tool incident timeline with ranked causes.
8. GitHub sign-in, roles, backend-for-frontend; local semantic embeddings and pgvector.
9. Evaluation suite; Docker; CI; Render and deployment guide.
10. **Novelty track:** public LogChunks benchmark → learned per-repository risk + incident feedback → full
    5-year git history → calibration → change guard → VS Code extension.
11. **Integrations:** 34 tools detected from the repository's own files, 27 webhook formats, 17 pull connectors.

---

## 9. Questions the jury is likely to ask

**"How is this different from GitHub Actions, Sentry or Datadog?"**
Each of those sees one tool. AEIP joins code, CI, deploys, logs, database and alerts on one clock and names
the change that caused the problem, with evidence. It also learns from confirmed incidents, and none of those
tools does that per repository.

**"Our company uses Jenkins, Datadog and PagerDuty, not GitHub Actions. Does it work?"**
Yes. The Integrations page finds those tools in the repository and connects them by webhook or by pulling
their APIs: 34 tools in all (`docs/INTEGRATIONS.md`). Anything else can post the generic event format.

**"Is there prior work?"**
Yes: Meta's Diff Risk Score (ICSE-SEIP 2025), Gandalf at Microsoft (NSDI 2020), DRS-OSS (2025, Llama-8B, needs
a GPU). AEIP's angle is different: labels come from **production incidents** confirmed by engineers; it is
**cold-start safe** for small teams (anchored model, threshold of 50 labels); it is **CPU-only and
explainable**; and **detection, attribution, learning and prevention are one loop**.

**"Why not just use an LLM for everything?"**
LLMs are not reproducible and can make things up. AEIP decides with deterministic, explainable rules and
models. The LLM only rewrites evidence into prose, and when it disagrees with the rules the confidence drops.
Everything works with no LLM at all.

**"What if AEIP is wrong?"**
Low confidence is flagged for human review. "Limited evidence" carries a warning. Nothing is automated. The
track record shows how often AEIP was right in this repository.

**"How does it scale?"**
It analyses incrementally per repository, caches analyses and explanations, and uses a bare read-only git
clone for history. Vectors go to pgvector. Each service is containerised and stateless apart from the
database and cache volume.

**"Does code leave the company?"**
No, for embeddings: the model runs locally. Groq is optional. When it is used, it receives redacted excerpts
only.

**"Why 0.35 for stack-trace files?"**
Those are hand-set, explainable weights, then checked on the 300-incident benchmark. The benchmark exposed a
bug: flag causes scored 26.5% before overlap was weighted by the share of traces. Learning these weights from
confirmed incidents is the same loop the risk model already uses.
