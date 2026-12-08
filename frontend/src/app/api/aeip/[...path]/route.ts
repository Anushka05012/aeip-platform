import http from "node:http";
import https from "node:https";
import { type NextRequest } from "next/server";
import { userFromGitHubToken } from "@/lib/auth/githubToken";
import { currentUser, hasRole, type Role, SESSION_COOKIE } from "@/lib/auth/session";

/**
 * Backend-for-frontend: the browser never talks to the intelligence service directly.
 * This handler checks the session and role, then forwards the call with a shared service
 * token (AEIP_SERVICE_TOKEN) and the caller's identity, which the Python API verifies again.
 */
const API = process.env.INTELLIGENCE_API_URL ?? "http://localhost:8001";

function requiredRole(method: string, path: string, search: URLSearchParams): Role {
    if (method === "POST" && path.startsWith("/api/events")) return "admin";
    // Connector settings decide where the organisation's API tokens are sent.
    if (method === "POST" && path === "/api/integrations/configure") return "admin";
    if (method === "POST") return "member"; // analyse, explain, ask: they spend GitHub and LLM quota
    if (path === "/api/incidents" && search.get("ai") === "1") return "member";
    return "viewer";
}

async function forward(request: NextRequest, params: Promise<{ path: string[] }>) {
    // A browser session, else a GitHub token from a tool such as the VS Code extension.
    const user = currentUser(request.cookies.get(SESSION_COOKIE)?.value)
        ?? await userFromGitHubToken(request.headers.get("authorization"));
    if (!user) return Response.json({ error: "Sign in to use AEIP." }, { status: 401 });
    const path = "/" + (await params).path.map(encodeURIComponent).join("/");
    if (!/^\/(health|api\/[a-z/-]+)$/.test(path)) return Response.json({ error: "Route not found" }, { status: 404 });
    const needed = requiredRole(request.method, path, request.nextUrl.searchParams);
    if (!hasRole(user, needed)) {
        return Response.json({ error: `Your role (${user.role}) cannot do this; it needs ${needed}.` }, { status: 403 });
    }
    const headers: Record<string, string> = {
        "Content-Type": request.headers.get("Content-Type") ?? "application/json",
        "X-AEIP-User": user.login,
        "X-AEIP-Role": user.role,
    };
    if (process.env.AEIP_SERVICE_TOKEN) headers["X-AEIP-Service-Token"] = process.env.AEIP_SERVICE_TOKEN;
    const body = request.method === "POST" ? await request.text() : undefined;
    // Analysing a large repository can take many minutes; reads should be quick.
    const timeoutMs = request.method === "POST" ? POST_TIMEOUT_MS : GET_TIMEOUT_MS;
    try {
        const upstream = await send(`${API}${path}${request.nextUrl.search}`, request.method, headers, body, timeoutMs);
        return new Response(upstream.text, {
            status: upstream.status,
            headers: { "Content-Type": upstream.contentType ?? "application/json", "Cache-Control": "no-store" },
        });
    } catch (error) {
        const code = (error as NodeJS.ErrnoException).code;
        if (code === "ECONNREFUSED") {
            return Response.json({ error: "The intelligence service is not running. Start it with: python scripts/serve.py" }, { status: 502 });
        }
        if (code === "ETIMEDOUT") {
            return Response.json({ error: `The intelligence service did not answer within ${Math.round(timeoutMs / 60_000)} minutes. Check the API terminal for errors.` }, { status: 504 });
        }
        return Response.json({ error: "Lost the connection to the intelligence service. Check the API terminal for errors." }, { status: 502 });
    }
}

const POST_TIMEOUT_MS = Number(process.env.AEIP_PROXY_POST_TIMEOUT_MS ?? 20 * 60_000);
const GET_TIMEOUT_MS = Number(process.env.AEIP_PROXY_GET_TIMEOUT_MS ?? 2 * 60_000);

/**
 * Forwards with node:http rather than fetch: Node's fetch gives up after 5 minutes without
 * response headers and cannot be configured without the undici package.
 */
function send(url: string, method: string, headers: Record<string, string>, body: string | undefined, timeoutMs: number) {
    return new Promise<{ status: number; contentType?: string; text: string }>((resolve, reject) => {
        const target = new URL(url);
        const outgoing = { ...headers, ...(body !== undefined ? { "Content-Length": String(Buffer.byteLength(body)) } : {}) };
        const req = (target.protocol === "https:" ? https : http).request(target, { method, headers: outgoing }, (res) => {
            const chunks: Buffer[] = [];
            res.on("data", (chunk: Buffer) => chunks.push(chunk));
            res.on("end", () => resolve({
                status: res.statusCode ?? 502,
                contentType: res.headers["content-type"],
                text: Buffer.concat(chunks).toString("utf-8"),
            }));
            res.on("error", reject);
        });
        req.setTimeout(timeoutMs, () => req.destroy(Object.assign(new Error("timed out"), { code: "ETIMEDOUT" })));
        req.on("error", reject);
        req.end(body);
    });
}

export async function GET(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
    return forward(request, context.params);
}

export async function POST(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
    return forward(request, context.params);
}
