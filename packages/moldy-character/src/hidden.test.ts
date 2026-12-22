import { describe, expect, it, vi } from "vitest";

vi.mock("./catalog.generated", async (load) => {
  const real = await load<typeof import("./catalog.generated")>();
  return {
    ...real,
    CATALOG_ITEMS: real.CATALOG_ITEMS.map((item) =>
      item.slot === "head" && item.id === "crown" ? { ...item, hidden: true } : item,
    ),
  };
});

const { itemsFor } = await import("./catalog");
const { randomAppearance, selectableOptions } = await import("./appearance");

describe("hidden catalog items", () => {
  it("keep their saved value but leave the choice lists", () => {
    expect(itemsFor("head").map((item) => item.id)).not.toContain("crown");
    expect(itemsFor("head", { includeHidden: true }).map((item) => item.id)).toContain("crown");
    expect(selectableOptions("head")).not.toContain("crown");
    expect(selectableOptions("head", "crown")).toContain("crown");
    expect(selectableOptions("face")).toContain("glasses");
  });

  it("are never drawn for a random appearance", () => {
    const random = vi.spyOn(Math, "random");
    try {
      const heads = selectableOptions("head");
      for (let i = 0; i < heads.length; i++) {
        random.mockReturnValue((i + 0.5) / heads.length);
        expect(randomAppearance().head).toBe(heads[i]);
      }
      expect(heads).not.toContain("crown");
    } finally {
      random.mockRestore();
    }
  });
});
