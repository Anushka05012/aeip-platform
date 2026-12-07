import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { AeipClient, type Assessment, changedFiles, escapeHtml, gitIn, renderReport, repositoryFromRemote, statusText,
    warningsFor } from "../src/core";

test("GitHub remotes in every common form", () => {
    assert.equal(repositoryFromRemote("https://github.com/SnehalBawanthade/aeip-platform.git"), "SnehalBawanthade/aeip-platform");
    assert.equal(repositoryFromRemote("https://github.com/psf/black"), "psf/black");
    assert.equal(repositoryFromRemote("git@github.com:pallets/click.git"), "pallets/click");
    assert.equal(repositoryFromRemote("ssh://git@github.com/encode/httpx.git\n"), "encode/httpx");
    assert.equal(repositoryFromRemote("https://token@github.com/a-b/c.d.git"), "a-b/c.d");
    assert.equal(repositoryFromRemote("https://gitlab.com/group/project.git"), null);
    assert.equal(repositoryFromRemote(""), null);
});

function repository() {
    const root = mkdtempSync(join(tmpdir(), "aeip-ext-"));
    const env = { ...process.env, GIT_AUTHOR_NAME: "ana", GIT_AUTHOR_EMAIL: "ana@example.com",
        GIT_COMMITTER_NAME: "ana", GIT_COMMITTER_EMAIL: "ana@example.com" };
    const git = (...args: string[]) => execFileSync("git", args, { cwd: root, env, stdio: "pipe" });
    git("init", "-q", "-b", "main");
    mkdirSync(join(root, "src"));
    writeFileSync(join(root, "src", "pay.py"), "A = 1\n");
    writeFileSync(join(root, "README.md"), "hello\n");
    writeFileSync(join(root, ".gitignore"), "*.log\n");
    git("add", ".");
    git("commit", "-q", "-m", "start");
    return { root, git };
}

test("changed files: branch commits since the base, plus staged, unstaged and new files; ignored files left out", async () => {
    const { root, git } = repository();
    git("checkout", "-q", "-b", "feature");
    mkdirSync(join(root, "db"));
    writeFileSync(join(root, "db", "0002_add.sql"), "ALTER TABLE pay ADD note text;\n");
    git("add", ".");
    git("commit", "-q", "-m", "migration");
    writeFileSync(join(root, "src", "pay.py"), "A = 2\n"); // unstaged
    writeFileSync(join(root, "src", "new.py"), "B = 1\n"); // untracked
    writeFileSync(join(root, "debug.log"), "noise\n"); // ignored
    const result = await changedFiles(gitIn(root));
    assert.equal(result.base, "main");
    assert.equal(result.branch, "feature");
    assert.deepEqual(result.files, ["db/0002_add.sql", "src/new.py", "src/pay.py"]);
});

test("changed files on the base branch itself are just the uncommitted ones", async () => {
    const { root } = repository();
    writeFileSync(join(root, "README.md"), "changed\n");
    const result = await changedFiles(gitIn(root));
    assert.deepEqual(result.files, ["README.md"]);
});

test("a configured base that does not exist falls back to uncommitted changes only", async () => {
    const { root } = repository();
    const result = await changedFiles(gitIn(root), "release/9");
    assert.equal(result.base, null);
    assert.deepEqual(result.files, []);
});

const report: Assessment = {
    repository: "acme/payments-api",
    change: { title: "Branch feature", number: null, author: "", url: "", state: "", files: 4, shown: 4, additions: 0, deletions: 0 },
    level: "high",
    findings: ["src/payment_service.py was a suspected cause of <script>alert(1)</script>"],
    files: [
        { path: "src/payment_service.py", status: "modified", kind: "code", additions: 0, deletions: 0, confirmedIncidents: 0,
            lastConfirmedIncident: null, suspectedIn: [{ id: "inc-1", title: "Refund errors", start: "" }], score: 81, level: "high",
            learned: { probability: 0.62, drivers: ["3 bug fixes"] }, tests: "not changed" },
        { path: "db/migrations/0043.sql", status: "modified", kind: "migration", additions: 0, deletions: 0, confirmedIncidents: 0,
            lastConfirmedIncident: null, suspectedIn: [], tests: undefined },
        { path: "src/util.py", status: "modified", kind: "code", additions: 0, deletions: 0, confirmedIncidents: 0,
            lastConfirmedIncident: null, suspectedIn: [], score: 45, level: "medium", tests: "changed" },
        { path: "docs/readme.md", status: "modified", kind: "docs", additions: 0, deletions: 0, confirmedIncidents: 0,
            lastConfirmedIncident: null, suspectedIn: [], score: 5, level: "low" },
    ],
    reviewers: [{ name: "priya", commits: 4, files: ["src/payment_service.py"] }],
    rollback: ["Redeploy the last good release.", "A redeploy does not undo the migration."],
    checks: ["Add or update tests for src/payment_service.py."],
    model: { active: false, message: "learning: 12 of 50 labelled files", meaning: "" },
};

test("editor warnings: one per file with something to say, serious ones as warnings", () => {
    const warnings = warningsFor(report);
    assert.deepEqual(warnings.map((item) => [item.path, item.severity]), [
        ["src/payment_service.py", "warning"], ["db/migrations/0043.sql", "warning"], ["src/util.py", "information"]]);
    assert.match(warnings[0].message, /suspected cause of: Refund errors/);
    assert.match(warnings[0].message, /62% learned chance/);
    assert.match(warnings[0].message, /its tests were not updated/);
    assert.match(warnings[1].message, /redeploy will not undo it/);
    assert.equal(statusText(report), "AEIP: high risk");
    assert.equal(statusText(null), "AEIP");
});

test("the report page escapes repository text and runs no scripts", () => {
    const html = renderReport(report, { dashboardUrl: "http://localhost:3000/", base: "main", branch: "feature" });
    assert.ok(!html.includes("<script>"));
    assert.ok(html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
    assert.ok(html.includes("default-src 'none'"));
    assert.ok(html.includes('href="http://localhost:3000/incidents?id=inc-1"'));
    assert.ok(html.includes("priya"));
    assert.equal(escapeHtml(`"'&`), "&quot;&#39;&amp;");
});

test("client: posts to the dashboard's API door with the GitHub token and reports errors plainly", async () => {
    const calls: { url: string; headers: Record<string, string>; body?: string }[] = [];
    const ok = new AeipClient("http://dash/", async (url, init) => {
        calls.push({ url, headers: init.headers, body: init.body });
        return { ok: true, status: 200, text: async () => JSON.stringify(report) };
    });
    const result = await ok.assess("acme/payments-api", ["src/a.py"], "Branch x", "gho_token");
    assert.equal(result.level, "high");
    assert.equal(calls[0].url, "http://dash/api/aeip/api/changes/assess");
    assert.equal(calls[0].headers.Authorization, "Bearer gho_token");
    assert.deepEqual(JSON.parse(calls[0].body!), { repository: "acme/payments-api", files: ["src/a.py"], title: "Branch x" });

    const answer = (status: number, body: string) => new AeipClient("http://dash", async () =>
        ({ ok: status < 400, status, text: async () => body }));
    await assert.rejects(answer(401, '{"error":"Sign in to use AEIP."}').assess(undefined, ["a"], ""),
        (error: { needsSignIn: boolean }) => error.needsSignIn);
    await assert.rejects(answer(404, '{"error":"x/y has not been analyzed yet. Analyze it from the Repositories page."}')
        .assess("x/y", ["a"], ""), (error: { notAnalyzed: boolean }) => error.notAnalyzed);
    await assert.rejects(answer(200, "<html>").assess(undefined, ["a"], ""), /did not answer with JSON/);
    await assert.rejects(new AeipClient("http://dash", async () => { throw new Error("ECONNREFUSED"); })
        .assess(undefined, ["a"], ""), /Cannot reach AEIP/);
});
