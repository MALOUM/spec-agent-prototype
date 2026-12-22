import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError, errorMessage, setCsrfToken, setUnauthenticatedHandler } from "./api";

function respond(status: number, body: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("client de l'API", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
    setCsrfToken("jeton-csrf");
  });
  afterEach(() => {
    fetchMock.mockReset();
    setCsrfToken("");
    setUnauthenticatedHandler(null);
    vi.unstubAllGlobals();
  });

  it("n'envoie pas le jeton CSRF sur une lecture", async () => {
    fetchMock.mockResolvedValue(respond(200, { items: [], total: 0 }));
    await api.runs(20, 0);
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/runs?limit=20&offset=0");
    expect(init?.headers).not.toHaveProperty("X-CSRF-Token");
    expect(init?.credentials).toBe("same-origin");
    expect(init?.redirect).toBe("error");
  });

  it("envoie le jeton CSRF sur une écriture", async () => {
    fetchMock.mockResolvedValue(respond(201, { id: "r1" }));
    await api.createRun({ repo: "a/b", ref: "", zip_key: "", template_id: "t", language: "français" });
    const [, init] = fetchMock.mock.calls[0] ?? [];
    expect(init?.method).toBe("POST");
    expect(init?.headers).toMatchObject({ "X-CSRF-Token": "jeton-csrf", "Content-Type": "application/json" });
  });

  it("encode les identifiants placés dans le chemin", async () => {
    fetchMock.mockResolvedValue(respond(200, {}));
    await api.run("../../admin");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/runs/..%2F..%2Fadmin");
  });

  it("traduit l'enveloppe d'erreur de l'API", async () => {
    fetchMock.mockResolvedValue(
      respond(422, { error: { code: "invalid_input", message: "Nom du dépôt invalide.", details: [{ field: "repo", reason: "format" }] } }),
    );
    const error = await api.run("x").catch((cause: unknown) => cause);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 422, code: "invalid_input", message: "Nom du dépôt invalide." });
    expect(errorMessage(error)).toContain("Nom du dépôt invalide.");
  });

  it("signale la session expirée, sauf pour les appels discrets", async () => {
    const handler = vi.fn();
    setUnauthenticatedHandler(handler);
    fetchMock.mockResolvedValue(respond(401, { error: { code: "unauthenticated", message: "Session expirée." } }));
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
    expect(handler).not.toHaveBeenCalled();
    fetchMock.mockResolvedValue(respond(401, { error: { code: "unauthenticated", message: "Session expirée." } }));
    await expect(api.templates()).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledOnce();
  });

  it("rend une erreur lisible quand le réseau tombe", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(api.templates()).rejects.toMatchObject({ status: 0, code: "network" });
  });
});
