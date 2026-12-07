"use client";

import { useEffect, useState } from "react";
import { Badge, Button, Empty, Notice, PageHeader, Panel, type Tone } from "@/components/ui";
import { configureIntegration, getIntegrations, rescanIntegrations, syncIntegrations } from "@/lib/intelligenceApi";
import { useActiveRepository } from "@/lib/useActiveRepository";
import { useSession } from "@/lib/useSession";
import { IntegrationTool, IntegrationsOverview, SyncResult } from "@/types";

const statusLabel: Record<IntegrationTool["status"], { text: string; tone: Tone }> = {
  connected: { text: "receiving data", tone: "good" },
  detected: { text: "not connected", tone: "warn" },
  error: { text: "sync failed", tone: "bad" },
  available: { text: "supported", tone: "neutral" },
};

function ago(iso: string | null | undefined): string {
  if (!iso) return "";
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 48) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} days ago`;
}

function CopyField({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return <div className="flex items-stretch gap-2">
    <code className="flex-1 min-w-0 px-2.5 py-1.5 rounded-[5px] border border-line bg-paper font-mono text-[12px] text-ink break-all">{value}</code>
    <Button className="h-auto" onClick={() => {
      navigator.clipboard?.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); });
    }}>{copied ? "Copied" : "Copy"}</Button>
  </div>;
}

function SyncLine({ result }: { result: SyncResult }) {
  return result.ok
    ? <p className="text-[12.5px] text-ink-2" role="status">Last pull {ago(result.time)}: {result.received} events read, {result.added} new.</p>
    : <Notice tone="bad">Last pull {ago(result.time)} failed: {result.error}</Notice>;
}

function PullForm({ tool, canConfigure, canSync, onChange }: {
  tool: IntegrationTool; canConfigure: boolean; canSync: boolean; onChange: (data: IntegrationsOverview) => void;
}) {
  const pull = tool.pullConnector!;
  const plain = pull.fields.filter((field) => !field.secret);
  const [values, setValues] = useState<Record<string, string>>(
    Object.fromEntries(plain.map((field) => [field.key, pull.settings[field.key] ?? field.default ?? ""])));
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function run(label: string, action: () => Promise<IntegrationsOverview>) {
    setBusy(label);
    setError("");
    try {
      onChange(await action());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed.");
    } finally {
      setBusy("");
    }
  }

  return <div className="flex flex-col gap-3">
    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
      {plain.map((field) => <label key={field.key} className="flex flex-col gap-1 text-[12px] text-muted">
        <span>{field.label}{field.required ? "" : " (optional)"}</span>
        <input value={values[field.key] ?? ""} disabled={!canConfigure || !!busy} placeholder={field.help}
          onChange={(event) => setValues((current) => ({ ...current, [field.key]: event.target.value }))}
          className="h-8 px-2.5 rounded-[5px] border border-line-strong bg-panel text-[13px] text-ink disabled:opacity-60" />
      </label>)}
    </div>
    <div className="flex flex-col gap-1">
      <p className="text-[12px] text-muted">Credentials are read from the intelligence service&apos;s environment
        (services/llm-service/.env), never typed here or stored by AEIP:</p>
      <ul className="flex flex-wrap gap-2">
        {pull.secrets.map((secret) => <li key={secret.key} className="flex items-center gap-1.5 text-[12.5px]">
          <code className="font-mono text-ink-2">{secret.env}</code>
          {secret.set ? <Badge tone="good">set</Badge> : <Badge tone={secret.required ? "bad" : "neutral"}>{secret.required ? "missing" : "not set"}</Badge>}
        </li>)}
      </ul>
    </div>
    {pull.note && <p className="text-[12px] text-muted">{pull.note}</p>}
    {pull.lastSync && <SyncLine result={pull.lastSync} />}
    {error && <Notice tone="bad">{error}</Notice>}
    <div className="flex items-center gap-2 flex-wrap">
      {canConfigure && <Button variant="primary" disabled={!!busy}
        onClick={() => run("save", () => configureIntegration(tool.id, values))}>
        {busy === "save" ? "Saving…" : pull.configured ? "Save settings" : "Connect"}</Button>}
      {pull.configured && canSync && <Button disabled={!!busy || !pull.ready}
        title={pull.ready ? "" : "Set the missing environment variables first"}
        onClick={() => run("sync", async () => (await syncIntegrations(tool.id)).integrations)}>
        {busy === "sync" ? "Pulling…" : "Pull now"}</Button>}
      {pull.configured && canConfigure && <Button variant="ghost" disabled={!!busy}
        onClick={() => run("remove", () => configureIntegration(tool.id, null))}>Disconnect</Button>}
      {!canConfigure && !pull.configured && <span className="text-[12px] text-muted">An admin can connect this.</span>}
    </div>
  </div>;
}

function Connect({ tool, canConfigure, canSync, onChange }: {
  tool: IntegrationTool; canConfigure: boolean; canSync: boolean; onChange: (data: IntegrationsOverview) => void;
}) {
  return <div className="mt-3 flex flex-col gap-4 border-t border-line pt-3">
    {tool.builtin && <p className="text-[12.5px] text-ink-2">{tool.setup}</p>}
    {tool.pullConnector && <section>
      <h4 className="text-[12px] font-medium text-ink mb-2">Pull from the {tool.pullConnector.name} API
        <span className="font-normal text-muted"> · works without a public URL, back-fills the last 7 days</span></h4>
      <PullForm tool={tool} canConfigure={canConfigure} canSync={canSync} onChange={onChange} />
    </section>}
    {tool.webhookEndpoint && <section>
      <h4 className="text-[12px] font-medium text-ink mb-1">Push with a webhook
        <span className="font-normal text-muted"> · real time, needs AEIP reachable from {tool.name}</span></h4>
      <p className="text-[12.5px] text-ink-2 mb-2">{tool.setup}</p>
      <CopyField value={tool.webhookEndpoint.url} />
    </section>}
    {tool.logsEndpoint && <section>
      <h4 className="text-[12px] font-medium text-ink mb-1">Send logs</h4>
      {!tool.pullConnector && <p className="text-[12.5px] text-ink-2 mb-2">{tool.setup}</p>}
      <CopyField value={`curl -X POST --data-binary @app.log -H "Content-Type: text/plain" "${tool.logsEndpoint.url}"`} />
    </section>}
  </div>;
}

function ToolRow({ tool, open, onToggle, canConfigure, canSync, onChange }: {
  tool: IntegrationTool; open: boolean; onToggle: () => void; canConfigure: boolean; canSync: boolean;
  onChange: (data: IntegrationsOverview) => void;
}) {
  const status = statusLabel[tool.status];
  const ways = [tool.builtin && "built in", tool.pull && "pull", tool.webhook && "webhook", tool.logs && "logs"].filter(Boolean).join(" · ");
  return <li className="px-4 py-3">
    <div className="flex items-start gap-3">
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[13.5px] font-medium text-ink">{tool.name}</span>
          <Badge tone={status.tone}>{status.text}</Badge>
          <span className="text-[12px] text-muted">{tool.categoryLabel} · {ways}</span>
        </div>
        {!!tool.evidence.length && <p className="mt-0.5 text-[12px] text-muted truncate">Found: {tool.evidence.join(" · ")}</p>}
        {tool.received.events > 0 && <p className="mt-0.5 text-[12px] text-ink-2">
          {tool.received.events} event{tool.received.events === 1 ? "" : "s"} received
          {tool.received.last && <>, latest {new Date(tool.received.last).toISOString().slice(0, 16).replace("T", " ")} UTC</>}
        </p>}
      </div>
      <Button variant={tool.status === "detected" ? "primary" : "secondary"} className="h-7 shrink-0" aria-expanded={open}
        onClick={onToggle}>{open ? "Close" : tool.status === "detected" ? "Connect" : "Details"}</Button>
    </div>
    {open && <Connect tool={tool} canConfigure={canConfigure} canSync={canSync} onChange={onChange} />}
  </li>;
}

export default function IntegrationsPage() {
  const repository = useActiveRepository();
  const { can } = useSession();
  const [data, setData] = useState<IntegrationsOverview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [syncReport, setSyncReport] = useState<SyncResult[] | null>(null);

  useEffect(() => {
    let live = true;
    getIntegrations(repository)
      .then((result) => { if (live) { setData(result); setError(""); } })
      .catch((reason: Error) => { if (live) setError(reason.message); });
    return () => { live = false; };
  }, [repository]);

  async function act(label: string, action: () => Promise<IntegrationsOverview>) {
    setBusy(label);
    setError("");
    try {
      setData(await action());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed.");
    } finally {
      setBusy("");
    }
  }

  const inUse = data?.tools.filter((tool) => tool.detected || tool.status === "connected" || tool.status === "error") ?? [];
  const others = data?.tools.filter((tool) => !inUse.includes(tool)) ?? [];
  const configured = data?.tools.some((tool) => tool.pullConnector?.configured) ?? false;
  const categories = [...new Set(others.map((tool) => tool.categoryLabel))];
  const row = (tool: IntegrationTool) => <ToolRow key={tool.id} tool={tool} open={open === tool.id}
    onToggle={() => setOpen(open === tool.id ? null : tool.id)} canConfigure={can("admin")} canSync={can("member")}
    onChange={setData} />;

  return <div className="flex flex-col gap-6">
    <PageHeader title="Integrations"
      meta={<>The tools {data?.repository ?? "this repository"} uses, read from its own files, and how each one&apos;s
        data reaches AEIP: deploys, CI, errors, alerts, logs, flags and tickets on one incident timeline.</>}
      actions={can("member") && <>
        {configured && <Button disabled={!!busy} onClick={() => act("sync", async () => {
          const result = await syncIntegrations();
          setSyncReport(result.results);
          return result.integrations;
        })}>{busy === "sync" ? "Pulling…" : "Pull all now"}</Button>}
        <Button disabled={!!busy} onClick={() => act("scan", () => rescanIntegrations())}>
          {busy === "scan" ? "Scanning…" : "Re-scan repository"}</Button>
      </>} />
    {error && <Notice tone="bad">{error}</Notice>}
    {data?.detectionError && <Notice tone="warn">Could not scan the repository: {data.detectionError}</Notice>}
    {syncReport && <Notice tone={syncReport.every((item) => item.ok) ? "good" : "warn"}>
      {syncReport.length ? syncReport.map((item) => `${item.connector}: ${item.ok ? `${item.added} new events` : item.error}`).join(" · ")
        : "No pull connectors are set up yet."}
    </Notice>}
    {!data && !error && <p className="text-[13px] text-muted">Scanning the repository…</p>}
    {data && <>
      <p className="text-[13px] text-ink-2 -mt-2" role="status">
        <span className="font-mono">{data.summary.inUse}</span> tool{data.summary.inUse === 1 ? "" : "s"} in use:{" "}
        <span className="font-mono">{data.summary.connected}</span> sending data,{" "}
        <span className="font-mono">{data.summary.needsSetup}</span> to connect.
        {data.detection && <span className="text-muted"> Scanned {data.detection.filesScanned} files from {data.detection.source},
          {" "}{ago(data.detection.detectedAt)}.</span>}
        {data.autoSyncMinutes > 0 && <span className="text-muted"> Pull connectors refresh every {data.autoSyncMinutes} min.</span>}
      </p>
      <Panel flush title="In use in this repository" aside={`${inUse.length} tools`}>
        {inUse.length ? <ul className="divide-y divide-line">{inUse.map(row)}</ul>
          : <Empty>No tools found in the repository&apos;s files. Connect one from the list below.</Empty>}
      </Panel>
      <div>
        <Button variant="ghost" onClick={() => setShowAll(!showAll)} aria-expanded={showAll}>
          {showAll ? "Hide" : "Show"} the other {others.length} supported tools</Button>
        {showAll && <div className="mt-3 flex flex-col gap-4">
          {categories.map((category) => <Panel flush key={category} title={category}>
            <ul className="divide-y divide-line">{others.filter((tool) => tool.categoryLabel === category).map(row)}</ul>
          </Panel>)}
          <p className="text-[12px] text-muted">Anything else can post the generic event format to{" "}
            <code className="font-mono">{data.publicUrl}/api/events?repository={data.repository}</code> (see docs/INTEGRATIONS.md).</p>
        </div>}
      </div>
      <p className="text-[12px] text-muted">
        Webhook URLs use {data.publicUrl} (set AEIP_PUBLIC_URL to the address tools can reach).
        {data.ingestKeyRequired && " Replace <AEIP_INGEST_KEY> with the ingest key from the service's .env."}
      </p>
    </>}
  </div>;
}
