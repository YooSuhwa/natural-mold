import { readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { CATALOG_ITEMS } from "../../catalog.generated";
import { packageId, packageSlot } from "../recipe-adapter";
import { RECIPE_ITEMS } from "./index";

const here = fileURLToPath(new URL(".", import.meta.url));

describe("ported item registry", () => {
  it("has one recipe and one item file for every studio and new item in the catalog", async () => {
    const studio = CATALOG_ITEMS.filter((item) => item.source === "studio").map((item) => item.slot + "/" + item.id);
    const made = CATALOG_ITEMS.filter((item) => item.source === "new").map((item) => item.slot + "/" + item.id);
    expect(made.length).toBeGreaterThan(0);
    expect(Object.keys(RECIPE_ITEMS).sort()).toEqual([...studio, ...made].sort());
    const files = readdirSync(here, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .flatMap((slot) =>
        readdirSync(join(here, slot.name))
          .filter((name) => name.endsWith(".ts") && !name.endsWith(".test.ts"))
          .map((name) => slot.name + "/" + name.slice(0, -3)),
      );
    expect(files.sort()).toEqual([...studio, ...made].sort());
    for (const key of files) {
      const item = await import(join(here, key + ".ts"));
      expect(RECIPE_ITEMS[key], key).toBe(item.recipe);
      if (made.includes(key)) {
        expect(item.studio, key).toBeUndefined();
        continue;
      }
      const [slot, id] = item.studio.split("/");
      expect(packageSlot(slot) + "/" + packageId(id), item.studio).toBe(key);
    }
  });
});
