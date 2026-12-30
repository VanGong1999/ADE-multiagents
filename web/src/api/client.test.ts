import { afterEach, describe, expect, it, vi } from "vitest";

import { artifactUrl, clearSession, get, hasToken, onSessionCleared, setToken } from "./client";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

afterEach(() => { clearSession(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("session-scoped responses", () => {
  it("discards a late artifact response after logout before creating a blob URL", async () => {
    setToken("session-a");
    const response = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn(() => response.promise));
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:late-secret");
    const download = artifactUrl("artifact-a");
    clearSession();
    response.resolve(new Response("private document", { status: 200 }));
    await expect(download).rejects.toMatchObject({ name: "AbortError" });
    expect(create).not.toHaveBeenCalled();
  });

  it("does not let an old 401 end a newer authenticated session", async () => {
    setToken("session-a");
    const response = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn(() => response.promise));
    const old = get("/api/v1/jobs");
    clearSession();
    setToken("session-b");
    const cleared = vi.fn();
    const off = onSessionCleared(cleared);
    response.resolve(new Response(JSON.stringify({ code: "REVOKED" }), { status: 401 }));
    await expect(old).rejects.toMatchObject({ name: "AbortError" });
    expect(hasToken()).toBe(true);
    expect(cleared).not.toHaveBeenCalled();
    off();
  });

  it("discards an old successful JSON response when its body arrives after scope changes", async () => {
    setToken("session-a");
    const body = deferred<unknown>();
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, headers: new Headers(), json: () => body.promise })));
    const old = get("/api/v1/jobs");
    await Promise.resolve();
    clearSession();
    setToken("session-b");
    body.resolve({ private_old_document: "hidden" });
    await expect(old).rejects.toMatchObject({ name: "AbortError" });
  });
});
