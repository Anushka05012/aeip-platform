import * as path from "node:path";
import * as vscode from "vscode";
import { AeipClient, AeipError, type Assessment, changedFiles, gitIn, renderReport, repositoryFromRemote, statusText,
    warningsFor } from "./core";

type LastCheck = { report: Assessment; root: string; base: string | null; branch: string | null };

let status: vscode.StatusBarItem;
let diagnostics: vscode.DiagnosticCollection;
let output: vscode.OutputChannel;
let panel: vscode.WebviewPanel | undefined;
let last: LastCheck | undefined;
let running = false;
let saveTimer: NodeJS.Timeout | undefined;

const settings = () => vscode.workspace.getConfiguration("aeip");

/** The repository root of the active editor's file, else of the first workspace folder. */
async function repositoryRoot(): Promise<string | null> {
    const candidates = [vscode.window.activeTextEditor?.document.uri, ...(vscode.workspace.workspaceFolders ?? []).map((f) => f.uri)]
        .filter((uri): uri is vscode.Uri => !!uri && uri.scheme === "file");
    for (const uri of candidates) {
        const folder = vscode.workspace.getWorkspaceFolder(uri)?.uri.fsPath ?? path.dirname(uri.fsPath);
        try {
            return (await gitIn(folder)(["rev-parse", "--show-toplevel"])).trim();
        } catch {
            // not a git repository: try the next one
        }
    }
    return null;
}

async function githubToken(prompt: boolean): Promise<string | undefined> {
    const session = await vscode.authentication.getSession("github", ["read:user"],
        prompt ? { createIfNone: true } : { silent: true });
    return session?.accessToken;
}

function setStatus(text: string, tooltip: string, level?: Assessment["level"] | "error") {
    status.text = `$(shield) ${text}`;
    status.tooltip = tooltip;
    status.backgroundColor = level === "high" || level === "error" ? new vscode.ThemeColor("statusBarItem.errorBackground")
        : level === "medium" ? new vscode.ThemeColor("statusBarItem.warningBackground") : undefined;
    status.show();
}

function showWarnings(check: LastCheck) {
    diagnostics.clear();
    const byFile = new Map<string, vscode.Diagnostic[]>();
    const dashboard = settings().get<string>("url", "http://localhost:3000").replace(/\/+$/, "");
    for (const warning of warningsFor(check.report)) {
        const diagnostic = new vscode.Diagnostic(new vscode.Range(0, 0, 0, 0), warning.message,
            warning.severity === "warning" ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Information);
        diagnostic.source = "AEIP change guard";
        diagnostic.code = { value: "report", target: vscode.Uri.parse(`${dashboard}/guard?files=${encodeURIComponent(warning.path)}`) };
        const file = path.join(check.root, ...warning.path.split("/"));
        byFile.set(file, [...(byFile.get(file) ?? []), diagnostic]);
    }
    for (const [file, items] of byFile) diagnostics.set(vscode.Uri.file(file), items);
}

function showReport(reveal: boolean) {
    if (!last) {
        void vscode.window.showInformationMessage("AEIP has not checked your changes yet.", "Check now")
            .then((choice) => choice && vscode.commands.executeCommand("aeip.checkChanges"));
        return;
    }
    if (!panel) {
        panel = vscode.window.createWebviewPanel("aeipReport", "AEIP change guard", vscode.ViewColumn.Beside,
            { enableScripts: false, enableCommandUris: false });
        panel.onDidDispose(() => { panel = undefined; });
    } else if (reveal) {
        panel.reveal(vscode.ViewColumn.Beside, true);
    }
    panel.webview.html = renderReport(last.report, { dashboardUrl: settings().get<string>("url", "http://localhost:3000"),
        base: last.base, branch: last.branch });
}

/**
 * Check the changes in this repository. `interactive` is a user's command: it may ask them to sign in,
 * offer to analyse the repository and opens the report. Background checks (on save) never prompt.
 */
async function check(interactive: boolean) {
    if (running) return;
    running = true;
    try {
        const root = await repositoryRoot();
        if (!root) {
            setStatus("AEIP: no git repository", "Open a folder that is a git repository.");
            if (interactive) void vscode.window.showWarningMessage("AEIP: open a folder that is a git repository.");
            return;
        }
        const git = gitIn(root);
        const configured = settings().get<string>("repository", "").trim();
        const remote = configured ? null : await git(["remote", "get-url", "origin"]).catch(() => "");
        const repository = configured || repositoryFromRemote(remote ?? "") || undefined;
        const { files, base, branch } = await changedFiles(git, settings().get<string>("baseBranch", "").trim());
        if (!files.length) {
            last = undefined;
            diagnostics.clear();
            setStatus("AEIP: no changes", `Nothing changed${base ? ` since ${base}` : ""}.`);
            if (interactive) void vscode.window.showInformationMessage(`AEIP: nothing changed${base ? ` since ${base}` : ""}.`);
            return;
        }
        setStatus("AEIP: checking…", `Checking ${files.length} changed file(s)`);
        output.appendLine(`[${new Date().toLocaleTimeString()}] ${repository ?? "(dashboard's repository)"}: ${files.length} file(s)`
            + `${base ? ` since ${base}` : ""}`);
        const client = new AeipClient(settings().get<string>("url", "http://localhost:3000"));
        const title = branch && branch !== "HEAD" ? `Branch ${branch}` : "Local changes";
        let token = await githubToken(false).catch(() => undefined);
        let report: Assessment;
        try {
            report = await client.assess(repository, files, title, token);
        } catch (error) {
            if (error instanceof AeipError && error.needsSignIn && interactive) {
                token = await githubToken(true);
                report = await client.assess(repository, files, title, token);
            } else if (error instanceof AeipError && error.notAnalyzed && interactive && repository) {
                const choice = await vscode.window.showWarningMessage(
                    `AEIP has not analysed ${repository} yet. Analyse it now? (reads its history from GitHub; about a minute)`,
                    "Analyse", "Cancel");
                if (choice !== "Analyse") throw error;
                await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification,
                    title: `AEIP: analysing ${repository}…` }, () => client.analyze(repository, token));
                report = await client.assess(repository, files, title, token);
            } else {
                throw error;
            }
        }
        last = { report, root, base, branch };
        showWarnings(last);
        setStatus(statusText(report), `${report.findings[0] ?? "Nothing in the evidence points at a risk."}\nClick for the full report.`,
            report.level);
        output.appendLine(`  → ${report.level} risk; ${report.findings.length} finding(s)`);
        if (interactive || panel) showReport(interactive);
    } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        output.appendLine(`  ✗ ${message}`);
        if (error instanceof AeipError && error.needsSignIn) {
            setStatus("AEIP: sign in", "AEIP needs you to sign in with GitHub. Click to check your changes.");
        } else if (error instanceof AeipError && error.notAnalyzed) {
            setStatus("AEIP: not analysed", `${message}\nClick to check and analyse it.`);
        } else {
            setStatus("AEIP: error", message, "error");
        }
        if (interactive) void vscode.window.showErrorMessage(`AEIP: ${message}`);
    } finally {
        running = false;
    }
}

export function activate(context: vscode.ExtensionContext) {
    status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
    status.name = "AEIP change guard";
    status.command = "aeip.statusClicked";
    diagnostics = vscode.languages.createDiagnosticCollection("aeip");
    output = vscode.window.createOutputChannel("AEIP");
    setStatus("AEIP", "AEIP change guard: click to check your changes.");

    context.subscriptions.push(status, diagnostics, output,
        vscode.commands.registerCommand("aeip.checkChanges", () => check(true)),
        vscode.commands.registerCommand("aeip.showReport", () => showReport(true)),
        vscode.commands.registerCommand("aeip.statusClicked", () => (last ? showReport(true) : check(true))),
        vscode.commands.registerCommand("aeip.clear", () => { diagnostics.clear(); last = undefined; setStatus("AEIP", "Cleared."); }),
        vscode.workspace.onDidSaveTextDocument(() => {
            if (!settings().get<boolean>("checkOnSave", true)) return;
            clearTimeout(saveTimer);
            saveTimer = setTimeout(() => void check(false), 1500);
        }),
        vscode.workspace.onDidChangeConfiguration((event) => {
            if (event.affectsConfiguration("aeip")) void check(false);
        }),
        { dispose: () => clearTimeout(saveTimer) });

    if (settings().get<boolean>("checkOnSave", true)) void check(false);
}

export function deactivate() {
    clearTimeout(saveTimer);
}
