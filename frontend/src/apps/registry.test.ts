import { describe, expect, it } from "vitest";

import { appForPath, APPS, appsFor } from "./registry";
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
    expect(appForPath("/apps/qa/campagnes/42")?.id).toBe("qa");
    expect(appForPath("/apps/po/backlogs/abc")?.id).toBe("po");
  });

  it("ne confond pas une adresse voisine ni le portail lui-même", () => {
    expect(appForPath("/")).toBeUndefined();
    expect(appForPath("/compte")).toBeUndefined();
    expect(appForPath("/apps/specifications-bis")).toBeUndefined();
  });

  it("ne garde que les applications ouvertes au compte", () => {
    expect(appsFor({ apps: [] })).toEqual([]);
    expect(appsFor({ apps: ["specifications", "inconnue"] }).map((app) => app.id)).toEqual(["specifications"]);
  });

  it("place chaque application sous /apps", () => {
    for (const app of APPS) expect(appBase(app)).toBe(`/apps/${app.id}`);
  });
});
