import { describe, expect, it } from "vitest";

import { appForPath, APPS } from "./registry";
import { appBase } from "./types";

describe("registre des applications", () => {
  it("donne à chaque application un identifiant unique et utilisable dans une adresse", () => {
    const ids = APPS.map((app) => app.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const id of ids) expect(id).toMatch(/^[a-z][a-z0-9-]*$/);
  });

  it("retrouve l'application d'une adresse", () => {
    expect(appForPath("/apps/specifications")?.id).toBe("specifications");
    expect(appForPath("/apps/specifications/runs/42")?.id).toBe("specifications");
  });

  it("ne confond pas une adresse voisine ni le portail lui-même", () => {
    expect(appForPath("/")).toBeUndefined();
    expect(appForPath("/compte")).toBeUndefined();
    expect(appForPath("/apps/specifications-bis")).toBeUndefined();
  });

  it("place chaque application sous /apps", () => {
    for (const app of APPS) expect(appBase(app)).toBe(`/apps/${app.id}`);
  });
});
