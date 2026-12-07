// Run from the repository root: npx tsx --test frontend/src/lib/auth/githubToken.test.ts
import assert from "node:assert/strict";
import { test } from "node:test";
import { bearerToken, userFromGitHubToken } from "./githubToken";

const configured = { AUTH_SECRET: "s", GITHUB_CLIENT_ID: "id", GITHUB_CLIENT_SECRET: "x", AEIP_MEMBERS: "octocat" } as unknown as NodeJS.ProcessEnv;
const token = (n: number) => `gho_${String(n).padStart(36, "0")}`;

function github(login: string | null, counter = { calls: 0 }) {
    return async (url: string, init: { headers: Record<string, string> }) => {
        counter.calls += 1;
        assert.equal(url, "https://api.github.com/user");
        assert.match(init.headers.Authorization, /^Bearer gho_/);
        return { ok: login !== null, json: async () => ({ login, name: "Octo Cat" }) };
    };
}

test("only well-formed bearer tokens are read", () => {
    assert.equal(bearerToken(`Bearer ${token(1)}`), token(1));
    assert.equal(bearerToken("Basic abc"), null);
    assert.equal(bearerToken("Bearer short"), null);
    assert.equal(bearerToken(`Bearer ${token(1)} extra`), null);
    assert.equal(bearerToken(undefined), null);
});

test("a GitHub token gets the role its login has on the website", async () => {
    const user = await userFromGitHubToken(`Bearer ${token(2)}`, configured, github("octocat"));
    assert.equal(user?.login, "octocat");
    assert.equal(user?.role, "member");
});

test("logins not on an allowlist, and tokens GitHub rejects, get nothing", async () => {
    assert.equal(await userFromGitHubToken(`Bearer ${token(3)}`, configured, github("mallory")), null);
    assert.equal(await userFromGitHubToken(`Bearer ${token(4)}`, configured, github(null)), null);
    assert.equal(await userFromGitHubToken(undefined, configured, github("octocat")), null);
});

test("GitHub is asked once per token within five minutes, and not at all in open mode", async () => {
    const counter = { calls: 0 };
    await userFromGitHubToken(`Bearer ${token(5)}`, configured, github("octocat", counter), 1_000);
    await userFromGitHubToken(`Bearer ${token(5)}`, configured, github("octocat", counter), 2_000);
    assert.equal(counter.calls, 1);
    await userFromGitHubToken(`Bearer ${token(5)}`, configured, github("octocat", counter), 1_000 + 6 * 60_000);
    assert.equal(counter.calls, 2);
    assert.equal(await userFromGitHubToken(`Bearer ${token(6)}`, {} as NodeJS.ProcessEnv, github("octocat", counter)), null);
    assert.equal(counter.calls, 2);
});

test("an unreachable GitHub is not cached", async () => {
    const failing = async () => { throw new Error("offline"); };
    assert.equal(await userFromGitHubToken(`Bearer ${token(7)}`, configured, failing), null);
    assert.equal((await userFromGitHubToken(`Bearer ${token(7)}`, configured, github("octocat")))?.login, "octocat");
});
