# AEIP demo walkthrough: step by step

A run sheet for the live demo. Follow the steps in order and tick each box as you go. Every step says what
to **do**, what you should **see**, what to **say**, and, where useful, how to **check** the answer outside
AEIP.

For the reasoning behind each card (formulas, code locations, jury questions), see
[DEMO_GUIDE.md](DEMO_GUIDE.md). This page is only the sequence.

Total time: about 20 minutes. Commands are for Windows PowerShell, run from the project folder
`aeip-platform` unless a step says otherwise.

---

## Part A: the day before (about 45 minutes, once)

**A1. Get the latest code.**
- [ ] `git checkout development` then `git pull origin development`
- See: `docs/DEMO_WALKTHROUGH.md`, `docs/DEMO_GUIDE.md` and `demo/black_incident.json` exist.

**A2. Add the keys.**
- [ ] Copy `.env.docker.example` to `.env.docker`, then set `GITHUB_TOKEN` (required for the live part).
  `GROQ_API_KEY` is optional: it adds AI-written summaries.
- [ ] Do the same in `services/llm-service/.env`. The scripts in A6 and step 17 read it.

**A3. Start AEIP.** Port 3000 is taken on this laptop, so use 3100 for the dashboard.
- [ ] `$env:AEIP_WEB_PORT="3100"; docker compose up --build`
- See (after a few minutes): the line `AEIP intelligence API listening`, then `Ready` from the web container.
- [ ] Open http://localhost:3100. The top bar shows **API online** with a green dot.
- [ ] Check that the sidebar has **Integrations** and **Change guard**. If it doesn't, the image is old: run
  the command again with `--build`.

**A4. Analyse the two live repositories** (Repositories page, one at a time).
- [ ] Type `Anushka05012/payflow-demo`, then click **Analyse**. It takes about 30 seconds.
- [ ] Type `psf/black`, then click **Analyse**. It takes a few minutes the first time, because it reads 5 years of git
  history.
- See: both repositories in **Analysed repositories**. For black, the pipeline log ends with **Risk learning:
  in use**.

**A5. Clone black for the checks.** Clone it outside this project, for example on the Desktop:
- [ ] `git clone https://github.com/psf/black C:\Users\agbha\Desktop\black`

**A6. Refresh the simulated black incident.** Black changes every day, and AEIP only looks at its last 40
commits.
- [ ] `cd services\llm-service`
- [ ] `python scripts/make_demo_incident.py --repository psf/black --out ../../demo/black_incident.json`
- [ ] **Write down** the commit SHA and the file it prints. That is the expected answer for step 17.

**A7. Install the VS Code extension.**
- [ ] `cd vscode-extension`, then `npm install`, then `npm run package`
- [ ] In VS Code: Extensions → `...` → **Install from VSIX...** → `aeip-change-guard-0.1.0.vsix`
- [ ] VS Code settings: set `aeip.url` to `http://localhost:3100`

**A8. Rehearse once,** then **reset** the verdicts you clicked during the rehearsal, so the track record
starts clean:
- [ ] `docker compose exec intelligence sh -c "rm -rf /app/data/cache/feedback /app/data/cache/events/psf__black.jsonl"`
- [ ] `docker compose restart intelligence`

  This keeps the analyses. Do **not** use `docker compose down -v`: it deletes everything, including the
  black analysis.

---

## Part B: 15 minutes before

- [ ] **B1.** Run `$env:AEIP_WEB_PORT="3100"; docker compose up` (without `--build`, so it starts fast). Then open
  http://localhost:3100.
- [ ] **B2.** Top bar: **API online**.
- [ ] **B3.** Repositories → click **Open** on `acme/payments-api`. Act 1 starts on the demo data.
- [ ] **B4.** Open these browser tabs, in this order:
  1. the dashboard
  2. https://github.com/Anushka05012/payflow-demo/actions
  3. https://github.com/psf/black/actions
  4. https://github.com/psf/black/pull/5703
  5. `https://github.com/psf/black/commit/<SHA from A6>`
  6. `docs/EVALUATION.md` (VS Code or GitHub)
- [ ] **B5.** Open a PowerShell window in `aeip-platform\services\llm-service` for step 17.
- [ ] **B6.** Open VS Code on `C:\Users\agbha\Desktop\black` for step 19.
- [ ] **B7.** Zoom the browser to 110–125% so the jury can read it.
- [ ] **B8.** Fallback: if the Wi-Fi fails, do Acts 1, 2 and 6 only. They work offline.

---

## Part C: the demo

### Opening (1 min)

**Step 1: The problem.** No clicking.
- Say: *"When production breaks, the first question is: what changed? The answer is spread over five tools: the
  repository, CI, the deploy platform, the logs and the database. Engineers line up timestamps by hand
  while customers are affected. And many failed builds are not caused by the code at all, but developers still
  dig through their own commits."*
- Say: *"AEIP connects those tools and answers with evidence. It also learns from every incident it
  explains, so it can warn about the next risky change before it is merged."*

### Act 1: Overview on the demo data (3 min, offline)

**Step 2: The top bar.**
- See: **Repository acme/payments-api (demo data)** and **API online · offline mode** (or *Groq LLM*).
- Say: *"This is a bundled payments service, so this part needs no internet. Offline mode means no LLM:
  everything you see is computed by explainable rules."*

**Step 3: The five tiles.**
- See: **4.0/week · 28.83 h · 50% · 48 h · 73/100**.
- Say, pointing at each tile:
  - *"Deployment frequency: 4 releases in 7 days."*
  - *"Lead time: hours from commit to a successful release."*
  - *"Change failure rate: 2 of 4 releases failed."*
  - *"Time to restore: 48 hours from the first failure to the next success of the same workflow, and one
    workflow is still failing."*
  - *"These are the four DORA metrics, the industry standard for delivery performance."*

**Step 4: Explain one score.** Move to **Riskiest files** and click **All files** (Change risk opens). Hover
the bar for `src/payment_service.py`.
- See: the breakdown **frequency 18 + churn 25 + complexity 15 + test gap 15 = 73**.
- Say: *"Six changes in a week, 940 lines churned, 61 new branches, and no test file. Every point of the score
  can be traced. Nothing is a black box."*

**Step 5: The learning panel** on the same page.
- See: **Learned from this repository: learning, 0 of 50**.
- Say: *"The demo repository is too young to learn from. Remember this panel: on black, in a few minutes, it
  will say 'in use'."*

### Act 2: Incidents (4 min)

**Step 6: The incident list.** Click **Incidents** in the sidebar.
- See: events from **deploy, database, alert, app**, and two incidents.
- Say: *"Errors from four different tools, grouped into incidents on one timeline."*

**Step 7: The first incident.** Click **Payment error rate above 5%**.
- See: cause **#1: Deploy of a6 to production (payments-api)**, labelled **strong evidence**.
- Do: read the evidence bullets aloud: how many minutes before the first error it went live; that it changed
  `payment_service.py`, which is in the stack traces; that the errors stopped after the rollback.
- Point at the signal percentages under the card.
- Say: *"Stack-trace files 35%, timing 25%, recovery 15%, and so on. It is a weighted sum you can read."*

**Step 8: The timeline.** Scroll down to **Timeline across tools**.
- See: commit → CI → deploy (outlined, **suspected cause**) → errors **×N** → alert → rollback → resolved.
- Say: *"This is the view engineers build by hand in a spreadsheet during an outage."*

**Step 9: The second incident.** Click **Payments DB p95 latency above 2s**.
- See: cause #1 is the **migration 0042 (CREATE INDEX)**: the errors stopped when it finished.
- Say: *"Not every incident is a code deploy. Migrations and config or feature-flag changes are ranked too."*

**Step 10: The learning loop.** On the first incident's #1 cause, click **This was the cause**.
- See: *"Recorded: N files labelled as having broken production"*. The track-record line at the top
  changes to **1 of 1**.
- Say: *"This is the new part. One click turns the incident into a training label. The risk model for this
  repository learns which changes actually break production. That is something existing tools do not do."*

**Step 11 (optional, only with Groq):** click **AI summary**.
- Say: *"The LLM only rewrites the evidence shown. It never decides."*

### Act 3: CI failures with known answers (4 min)

**Step 12: Switch to PayFlow.** Repositories → click **Open** on `Anushka05012/payflow-demo` → **CI failures**.
- Say: *"We built this repository with planned failures, so the right answer was known before AEIP looked at
  it."*

**Step 13: Three failures.** Click **Explain** on each of these three, in this order:

| Commit message | AEIP should say | The point |
|---|---|---|
| `refactor: extract retry loop from payment flow` | **Caused by the code change**, `service.py` marked *in error output* | it finds the guilty file |
| `docs: add on-call notes to the runbook` | **Not caused by the code change**, infrastructure | the docs author is cleared |
| `chore: deploy to the new container registry` | **Caused by the code change**: a network error right after a config change | it is not fooled by "network error" |

- On the docs one, point at **Why (rule-based signals)** and **Error output (secrets redacted)**.
- Say: *"Someone who changed only documentation would lose an hour on this failure. AEIP says it was not their
  change, and shows why."*
- Check: switch to the PayFlow Actions tab, open the same run, and show that the error line is the same.

### Act 4: A real, large repository: psf/black (8 min)

**Step 14: Switch to black.** Repositories → click **Open** on `psf/black`. Point at the pipeline log.
- Say: *"This is Python's standard formatter: 42,000 stars and years of history. Everything that follows can be
  checked on GitHub."*

**Step 15: Overview and Change risk.**
- Overview: real DORA metrics and real failed runs.
- **Change risk:** the panel now says **in use**. Show the **track record** table.
- Say: *"When AEIP said 20 to 40 percent, about that share actually broke. The confidence means what it says.
  We measured a calibration error of 0.036."*
- Check: in the black clone, run `git log --since="<window start>" --numstat --format= -- <a file from the table>`
  and compare the changes and lines.

**Step 16: Change guard.** Click **Change guard**, type **5703**, then click **Check pull request**.
- See: risk level, **What could break**, **Before merging**, **Suggested reviewers**, **rollback plan**, and
  the file table.
- Check: switch to the PR 5703 tab → **Files changed**: the same 4 files. Then run
  `git shortlog -sn --since="1 year ago" -- <those files>` in the clone: the same top reviewers.
- Say: *"Before merging, it tells you what could break, who knows this code, and what a revert will not undo."*

**Step 17: A simulated incident on black** (say clearly that it is simulated). In the PowerShell window from B5:
- [ ] `python scripts/send_events.py --repository psf/black --events ../../demo/black_incident.json`
- Do: **Incidents** in the dashboard (refresh the page).
- See: the **commit from A6 ranked #1, strong evidence**: *"went live 25 min before the first error"*,
  *"changed src/black/…, which appears in the stack traces of 7 errors"*.
- Check: switch to the commit tab. It changed that file.
- Do: click **This was the cause**. Then **Change guard** → enter that file in the box → click **Check files**.
- See: **"was the confirmed cause of 1 incident"**.
- Say: *"Black publishes no production errors, so the errors are simulated, but the commit and the code are
  real. The incident accuracy we report comes from 300 benchmark incidents: 84% right first, against 63% for
  blaming the latest change."*

**Step 18: Integrations.** Click **Integrations**.
- See: black's own tools detected (**GitHub Actions**, **GitHub Deployments**) with the files that show it.
  Click **Show the other supported tools**: 34 tools.
- Say: *"AEIP reads the repository to find the tools it uses. Tokens stay in the server's environment and are
  never typed into a page or stored."*

### Act 5: Before merging, in the editor and in CI (2 min)

**Step 19: VS Code.** In the black clone:
- [ ] `git checkout -b demo-change`
- [ ] Edit a line in `src/black/linegen.py` and save. Do **not** touch `tests/`.
- See: the status bar shows **AEIP: … risk**, and the Problems panel has a warning such as *tests not
  updated*.
- Do: click the status bar item. The full report opens beside the code.
- Say: *"The same check runs where developers work, before they push."*

**Step 20: CI.** Open `.github/workflows/ci.yml` in this repository and show the job **Change guard (report only)**.
- Say: *"Every pull request gets the report in its GitHub summary. It needs plain Python and no server."*
- Afterwards, reset the clone: `git checkout -- . ; git checkout main`.

### Act 6: Evidence and close (2 min)

**Step 21: Results.** Open `docs/EVALUATION.md` and show the summary table.

| Question | Result | Compared with |
|---|---|---|
| CI failure caused by its commit? | **97.4%** accuracy | 89.7% before the fixes |
| Which change caused the incident? | **84.3%** right first | 63.0% for "latest change" |
| Ask the codebase finds the right file? | **80%** in top 5 | 68% for keyword search |
| Why did a real build fail? (public LogChunks dataset) | **83.6%** | 62.0% for "last 40 lines" |
| Learned risk model (8 real repositories) | **AUC 0.737** | 0.647 for fixed weights |
| Is the confidence honest? | calibration error **0.036** | 0 is perfect |

- Say: *"Every number can be reproduced with one script. Where the result was mixed, for example the learned model
  with fewer than 50 labels, we say so, and AEIP only uses the learned model where it helped."*

**Step 22: Close.**
- Say: *"AEIP explains incidents and CI failures with evidence, learns from each confirmed cause, and warns
  before the next risky change, in the dashboard, in CI and in the editor. It is explainable, runs on a CPU,
  and never changes anything on its own."*

---

## If something goes wrong

| Problem | Fix during the demo |
|---|---|
| Top bar says **API offline** | `docker compose restart intelligence`, wait 20 seconds, refresh |
| A page shows "Route not found" or the sidebar has no Change guard | old image: say you will switch to the demo data, and run `docker compose up --build` afterwards |
| "GitHub rate limit" | `GITHUB_TOKEN` is missing from `.env.docker`. Continue with PayFlow and the demo data: they are cached |
| Black analysis takes too long | it is cached after A4. If it was not done, skip Act 4 steps 14 to 16 and show PayFlow |
| Step 17 shows another commit at #1 | black moved since A6. Say so, then open the commit AEIP ranked and show that it changed the file in the traces. Rerun A6 next time |
| `send_events.py` is refused (401) | `AEIP_INGEST_KEY` is set: put the same value in `services/llm-service/.env` |
| No internet at all | Acts 1, 2 and 6 only, then show screenshots of Acts 3 to 5 |
| A jury member asks something you are unsure of | look in [DEMO_GUIDE.md](DEMO_GUIDE.md) section 9 (prepared questions) or section 4 (every card) |
