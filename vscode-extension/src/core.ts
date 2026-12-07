/**
 * Everything the extension does that does not need VS Code: finding the changed files with git,
 * calling AEIP, and turning its report into editor warnings and a page. Kept free of the `vscode`
 * module so it runs under plain Node tests.
 */
import { execFile } from "node:child_process";

export type Level = "high" | "medium" | "low";

export type GuardFile = {
    path: string;
    status: string;
    kind: "code" | "test" | "migration" | "dependency" | "config" | "docs" | "other";
    additions: number;
    deletions: number;
    confirmedIncidents: number;
    lastConfirmedIncident: string | null;
    suspectedIn: { id: string; title: string; start: string }[];
    score?: number;
    level?: string;
    reasons?: string[];
    pastFixes?: number;
    dependents?: number;
    learned?: { probability: number; drivers: string[]; trackRecord?: string } | null;
    tests?: "changed" | "other tests changed" | "not changed" | "none";
};

export type Assessment = {
    repository: string;
    change: { title: string; number: number | null; author: string; url: string; state: string; files: number; shown: number;
        additions: number; deletions: number };
    level: Level;
    findings: string[];
    files: GuardFile[];
    reviewers: { name: string; commits: number; files: string[] }[];
    rollback: string[];
    checks: string[];
    model: { active: boolean; message: string; meaning: string };
};

// ---------------------------------------------------------------- git

export type Git = (args: string[]) => Promise<string>;

/** Runs git in `cwd`; rejects with git's own message. */
export function gitIn(cwd: string): Git {
    return (args) => new Promise((resolve, reject) => {
        execFile("git", args, { cwd, maxBuffer: 10 * 1024 * 1024, windowsHide: true }, (error, stdout, stderr) => {
            if (error) reject(new Error((stderr || error.message).trim()));
            else resolve(stdout);
        });
    });
}

/** "owner/name" from a GitHub remote URL (https, ssh or scp-style), or null for other hosts. */
export function repositoryFromRemote(url: string): string | null {
    const match = /github\.com[:/]+([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+?)(?:\.git)?\/?$/.exec(url.trim());
    return match ? `${match[1]}/${match[2]}` : null;
}

async function tryGit(git: Git, args: string[]): Promise<string | null> {
    try {
        return (await git(args)).trim();
    } catch {
        return null;
    }
}

/** The branch this work will merge into: the setting, else origin's default branch, else main/master. */
export async function findBase(git: Git, configured = ""): Promise<string | null> {
    const candidates = configured ? [configured] : [];
    const remoteHead = await tryGit(git, ["rev-parse", "--abbrev-ref", "origin/HEAD"]);
    if (!configured && remoteHead && remoteHead !== "origin/HEAD") candidates.push(remoteHead);
    if (!configured) candidates.push("origin/main", "origin/master", "main", "master");
    for (const candidate of candidates) {
        if (await tryGit(git, ["rev-parse", "--verify", "--quiet", `${candidate}^{commit}`])) return candidate;
    }
    return null;
}

function lines(text: string | null): string[] {
    return (text ?? "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

export type ChangedFiles = { files: string[]; base: string | null; branch: string | null };

/**
 * What this developer is about to merge: commits on the branch since it left the base, plus staged,
 * unstaged and new (untracked, not ignored) files. Paths are relative to the repository root.
 */
export async function changedFiles(git: Git, configuredBase = ""): Promise<ChangedFiles> {
    const base = await findBase(git, configuredBase);
    const branch = await tryGit(git, ["rev-parse", "--abbrev-ref", "HEAD"]);
    const committed = base ? lines(await tryGit(git, ["diff", "--name-only", `${base}...HEAD`])) : [];
    const working = lines(await tryGit(git, ["diff", "--name-only", "HEAD"]));
    const untracked = lines(await tryGit(git, ["ls-files", "--others", "--exclude-standard"]));
    const files = [...new Set([...committed, ...working, ...untracked])].sort();
    return { files, base, branch };
}

// ---------------------------------------------------------------- AEIP API

export class AeipError extends Error {
    constructor(message: string, readonly status: number) {
        super(message);
    }
    get needsSignIn() {
        return this.status === 401;
    }
    get notAnalyzed() {
        return this.status === 404 && /has not been analy[sz]ed/i.test(this.message);
    }
}

type Fetch = (url: string, init: { method: string; headers: Record<string, string>; body?: string }) =>
    Promise<{ ok: boolean; status: number; text(): Promise<string> }>;

/**
 * Talks to the AEIP dashboard's backend-for-frontend, the same door the website uses, so roles and the
 * audit log apply to the extension too. `token` is a GitHub token (VS Code's GitHub sign-in); the
 * dashboard checks it with GitHub and never stores it. Without login configured, no token is needed.
 */
export class AeipClient {
    constructor(private readonly baseUrl: string, private readonly fetcher: Fetch = fetch as unknown as Fetch) {}

    private async call<T>(path: string, body: unknown, token?: string): Promise<T> {
        const headers: Record<string, string> = { "Content-Type": "application/json", Accept: "application/json" };
        if (token) headers.Authorization = `Bearer ${token}`;
        let response;
        try {
            response = await this.fetcher(`${this.baseUrl.replace(/\/+$/, "")}/api/aeip${path}`, {
                method: "POST", headers, body: JSON.stringify(body),
            });
        } catch {
            throw new AeipError(`Cannot reach AEIP at ${this.baseUrl}. Is the dashboard running? (setting "aeip.url")`, 0);
        }
        const text = await response.text();
        let data: unknown;
        try {
            data = JSON.parse(text);
        } catch {
            throw new AeipError(`AEIP at ${this.baseUrl} did not answer with JSON (HTTP ${response.status}). Check "aeip.url".`,
                response.status);
        }
        if (!response.ok) {
            const message = (data as { error?: string })?.error ?? `HTTP ${response.status}`;
            throw new AeipError(message, response.status);
        }
        return data as T;
    }

    assess(repository: string | undefined, files: string[], title: string, token?: string): Promise<Assessment> {
        return this.call<Assessment>("/api/changes/assess", { repository, files, title }, token);
    }

    analyze(repository: string, token?: string): Promise<unknown> {
        return this.call("/api/repositories/analyze", { repository }, token);
    }
}

// ---------------------------------------------------------------- report → editor

export type Warning = { path: string; severity: "warning" | "information"; message: string };

const percent = (value: number) => `${Math.round(value * 100)}%`;

/** One editor warning per changed file that has something to say; files with nothing to report get none. */
export function warningsFor(report: Assessment): Warning[] {
    const result: Warning[] = [];
    for (const file of report.files) {
        const parts: string[] = [];
        if (file.confirmedIncidents) {
            parts.push(`caused ${file.confirmedIncidents} confirmed incident${file.confirmedIncidents === 1 ? "" : "s"}`);
        }
        if (file.suspectedIn.length) parts.push(`suspected cause of: ${file.suspectedIn.map((item) => item.title).join("; ")}`);
        if (file.learned && file.learned.probability >= 0.3) {
            parts.push(`${percent(file.learned.probability)} learned chance of needing a bug fix within 90 days`);
        }
        if (file.level === "high" || file.level === "medium") parts.push(`${file.level} change risk (score ${file.score})`);
        if (file.kind === "migration") parts.push("database migration: a redeploy will not undo it");
        if (file.kind === "code" && (file.tests === "none" || file.tests === "not changed")) {
            parts.push(file.tests === "none" ? "no tests found for this file" : "its tests were not updated");
        }
        if (!parts.length) continue;
        const serious = file.confirmedIncidents > 0 || file.suspectedIn.length > 0 || file.level === "high"
            || (file.learned?.probability ?? 0) >= 0.5 || file.kind === "migration";
        result.push({ path: file.path, severity: serious ? "warning" : "information", message: `AEIP: ${parts.join(" · ")}` });
    }
    return result;
}

export function statusText(report: Assessment | null): string {
    if (!report) return "AEIP";
    const label = { high: "high risk", medium: "medium risk", low: "low risk" }[report.level];
    return `AEIP: ${label}`;
}

// ---------------------------------------------------------------- report → page

export function escapeHtml(value: unknown): string {
    return String(value ?? "").replace(/[&<>"']/g, (char) =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]!);
}

function safeUrl(value: string): string {
    return /^https?:\/\//i.test(value) ? value : "#";
}

const list = (items: string[], ordered = false) => {
    const tag = ordered ? "ol" : "ul";
    return `<${tag}>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</${tag}>`;
};

/** The report as a self-contained page: no scripts, every value escaped (it holds commit text from the repository). */
export function renderReport(report: Assessment, context: { dashboardUrl: string; base: string | null; branch: string | null }): string {
    const dashboard = context.dashboardUrl.replace(/\/+$/, "");
    const files = report.files.map((file) => {
        const incidents = [
            file.confirmedIncidents ? `<span class="badge bad">caused ${file.confirmedIncidents}</span>` : "",
            ...file.suspectedIn.map((item) =>
                `<a href="${escapeHtml(safeUrl(`${dashboard}/incidents?id=${encodeURIComponent(item.id)}`))}">${escapeHtml(item.title)}</a>`),
        ].filter(Boolean).join("<br>") || "–";
        const learned = file.learned ? percent(file.learned.probability) : "–";
        const title = [...(file.reasons ?? []), ...(file.learned?.drivers ?? []), file.learned?.trackRecord ?? ""].filter(Boolean).join("\n");
        return `<tr title="${escapeHtml(title)}"><td class="mono">${escapeHtml(file.path)}</td><td>${escapeHtml(file.kind)}</td>`
            + `<td class="num">${file.score ?? "–"}</td><td class="num">${learned}</td><td>${escapeHtml(file.tests ?? "–")}</td>`
            + `<td>${incidents}</td></tr>`;
    }).join("");
    const reviewers = report.reviewers.length
        ? `<ul>${report.reviewers.map((item) => `<li><b>${escapeHtml(item.name)}</b> · ${item.commits} commit${item.commits === 1 ? "" : "s"} to `
            + `<span class="mono">${escapeHtml(item.files.join(", "))}</span></li>`).join("")}</ul>`
        : "<p class=\"muted\">Nobody else changed these files in the last year.</p>";
    const scope = context.branch
        ? `Branch <span class="mono">${escapeHtml(context.branch)}</span>${context.base ? ` against <span class="mono">${escapeHtml(context.base)}</span>` : ""}, with uncommitted changes`
        : "Uncommitted changes";
    const shown = report.change.shown < report.change.files ? ` (first ${report.change.shown} shown)` : "";
    const model = report.model.active ? `Learned: ${escapeHtml(report.model.meaning)}` : escapeHtml(report.model.message);
    return `<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';">
<style>
body{font-family:var(--vscode-font-family);font-size:13px;color:var(--vscode-foreground);padding:4px 16px 24px;line-height:1.5}
h1{font-size:18px;margin:12px 0 4px}h2{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--vscode-descriptionForeground);margin:20px 0 6px}
.muted{color:var(--vscode-descriptionForeground)}.mono{font-family:var(--vscode-editor-font-family)}
.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.high,.bad{background:var(--vscode-inputValidation-errorBackground,#5a1d1d);border:1px solid var(--vscode-inputValidation-errorBorder,#be1100)}
.medium{background:var(--vscode-inputValidation-warningBackground,#352a05);border:1px solid var(--vscode-inputValidation-warningBorder,#b89500)}
.low{background:var(--vscode-inputValidation-infoBackground,#063b49);border:1px solid var(--vscode-inputValidation-infoBorder,#1b80b2)}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--vscode-panel-border);vertical-align:top}
th{font-weight:600;color:var(--vscode-descriptionForeground)}.num{text-align:right}a{color:var(--vscode-textLink-foreground)}
ul,ol{padding-left:20px;margin:4px 0}
</style></head><body>
<h1>Change guard <span class="badge ${report.level}">${report.level} risk</span></h1>
<p class="muted">${scope} · ${report.change.files} file${report.change.files === 1 ? "" : "s"}${shown} · <span class="mono">${escapeHtml(report.repository)}</span></p>
<h2>What could break</h2>${report.findings.length ? list(report.findings) : "<p>Nothing in the evidence points at a risk: no risky files, incidents or untested code.</p>"}
<h2>Before merging</h2>${report.checks.length ? list(report.checks, true) : "<p>Normal review is enough.</p>"}
<h2>Suggested reviewers</h2>${reviewers}
<h2>If it goes wrong: rollback plan</h2>${list(report.rollback, true)}
<h2>Files</h2><table><thead><tr><th>File</th><th>Kind</th><th class="num">Risk</th><th class="num">Learned</th><th>Tests</th><th>Incidents</th></tr></thead><tbody>${files}</tbody></table>
<p class="muted">Scores describe each file with this change included. ${model}. Hover a row for its reasons.</p>
<p class="muted">AEIP only reports: it never changes your code or blocks a commit. <a href="${escapeHtml(safeUrl(`${dashboard}/guard`))}">Open in the dashboard</a></p>
</body></html>`;
}
