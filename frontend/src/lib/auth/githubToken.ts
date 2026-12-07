/**
 * Sign-in for tools that are not a browser (the VS Code extension): the caller sends a GitHub token as
 * "Authorization: Bearer ...". AEIP asks GitHub whose token it is and gives that login the same role the
 * website would (AEIP_ADMINS / AEIP_MEMBERS / AEIP_VIEWERS). The token is used only for that one lookup
 * and never stored; the answer is cached for a few minutes under a hash of the token.
 */
import { createHash } from "node:crypto";
import { authEnabled, roleFor, type SessionUser } from "./session";

const CACHE_MS = 5 * 60_000;
const MAX_CACHED = 500;
const cache = new Map<string, { user: SessionUser | null; until: number }>();

type Fetch = (url: string, init: { headers: Record<string, string> }) => Promise<{ ok: boolean; json(): Promise<unknown> }>;

export function bearerToken(header: string | null | undefined): string | null {
    const match = /^Bearer\s+([A-Za-z0-9_.-]{20,255})$/i.exec((header ?? "").trim());
    return match ? match[1] : null;
}

export async function userFromGitHubToken(header: string | null | undefined, env: NodeJS.ProcessEnv = process.env,
    fetcher: Fetch = fetch as unknown as Fetch, now = Date.now()): Promise<SessionUser | null> {
    if (!authEnabled(env)) return null; // open mode: the caller is already the local developer
    const token = bearerToken(header);
    if (!token) return null;
    const key = createHash("sha256").update(token).digest("hex");
    const hit = cache.get(key);
    if (hit && hit.until > now) return hit.user;

    let user: SessionUser | null = null;
    try {
        const response = await fetcher("https://api.github.com/user", {
            headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "User-Agent": "aeip" },
        });
        if (response.ok) {
            const profile = (await response.json()) as { login?: string; name?: string | null; avatar_url?: string };
            const role = profile.login ? roleFor(profile.login, env) : null;
            if (profile.login && role) {
                user = { login: profile.login, name: profile.name ?? profile.login, avatar: profile.avatar_url ?? "", role,
                    exp: now + CACHE_MS };
            }
        }
    } catch {
        return null; // GitHub unreachable: do not cache, let the next call try again
    }
    if (cache.size >= MAX_CACHED) cache.clear();
    cache.set(key, { user, until: now + CACHE_MS });
    return user;
}
