# AEIP Change Guard for VS Code

AEIP's change guard, in the editor: before you merge, see what your change could break, who should
review it and how to undo it. The answer comes from your repository's own history and incidents.

- **Status bar:** `AEIP: high risk` / `medium risk` / `low risk` for everything on your branch plus
  uncommitted work. It re-checks in the background after you save. Click it for the full report.
- **Problems panel:** a warning on each changed file that has something to say. For example: it was a
  suspected cause of an incident, it has a high learned chance of needing a bug fix, it is a migration
  that a redeploy will not undo, or its tests were not updated.
- **Report panel:** the same report as the dashboard's Change guard page. It covers findings, checks
  before merging, suggested reviewers, the rollback plan and per-file scores with their reasons
  (hover a row).
- **Source Control view:** a shield button runs the check.

The extension only reports. It never edits code, blocks a commit or writes to GitHub.

## How it works

1. **Changed files:** `git diff --name-only <base>...HEAD`, plus staged, unstaged and new files.
   Ignored files are left out. The base is origin's default branch, else `main` or `master`
   (setting `aeip.baseBranch`).
2. **Repository:** `owner/name` from the `origin` remote (setting `aeip.repository` overrides it).
   If GitHub has moved the repository, AEIP follows it.
3. **Check:** a `POST /api/changes/assess` request through the AEIP dashboard. This is the same entry
   point the website uses, so roles and the audit log apply.
4. **Sign-in:** if the dashboard has GitHub login turned on, VS Code asks you once to sign in with
   GitHub. The dashboard asks GitHub who you are and gives you the same role as on the website
   (`AEIP_ADMINS`, `AEIP_MEMBERS`, `AEIP_VIEWERS`). The token is not stored. Checking a change needs
   the **member** role. Without login configured (local development), no sign-in is needed.

If the repository has not been analysed yet, the extension offers to analyse it. That takes about a
minute the first time.

## Install

Requires VS Code 1.90 or later, and a running AEIP dashboard and API (see the main README).

```bash
cd vscode-extension
npm install
npm run package          # builds aeip-change-guard-0.1.0.vsix
```

In VS Code, open the Extensions view, click `...`, then **Install from VSIX...**, and pick the file.
From a terminal you can run `code --install-extension aeip-change-guard-0.1.0.vsix` instead.

To develop it, open this folder in VS Code and press **F5**. That opens a second VS Code window with
the extension loaded.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `aeip.url` | `http://localhost:3000` | The AEIP dashboard (local or hosted) |
| `aeip.repository` | from `origin` | `owner/name`; use `acme/payments-api` to try the demo data |
| `aeip.baseBranch` | origin's default | The branch your work will merge into |
| `aeip.checkOnSave` | `true` | Re-check in the background after saving (never prompts) |

## Try it on the demo data

Set `aeip.repository` to `acme/payments-api`, then edit or create `src/payment_service.py` and
`db/migrations/0043_refund_status.sql` in any git repository. The status bar turns to
`AEIP: high risk`. The payment file is flagged as a suspected cause of the demo incident, and the
migration is flagged because a redeploy will not undo it.

## Tests

```bash
npm test     # 7 tests: remotes, changed files on a real temporary repository, warnings, page escaping, API errors
```
