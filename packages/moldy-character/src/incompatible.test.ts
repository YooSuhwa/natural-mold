import { describe, expect, it, vi } from "vitest";

vi.mock("./catalog.generated", async (load) => {
  const real = await load<typeof import("./catalog.generated")>();
  return {
    ...real,
    INCOMPATIBLE: {
      "head/crown": ["top/flower", "face/glasses"],
      "top/flower": ["head/crown"],
      "face/glasses": ["head/crown"],
    },
  };
});

const { conflictingSlots, defaultAppearance, isCompatible, randomAppearance, selectableOptions } = await import(
  "./appearance"
);

describe("incompatible catalog items", () => {
  const look = { ...defaultAppearance("example"), top: "flower", head: "none", face: "glasses" } as const;

  it("names the worn slots that block a choice", () => {
    expect(conflictingSlots(look, "head", "crown")).toEqual(["top", "face"]);
    expect(conflictingSlots(look, "head", "beret")).toEqual([]);
    expect(conflictingSlots({ ...look, top: "sprout", face: "none" }, "head", "crown")).toEqual([]);
    expect(isCompatible(look)).toBe(true);
    expect(isCompatible({ ...look, head: "crown" })).toBe(false);
  });

  it("leave the choice list while a blocking item is worn and keep the current value", () => {
    expect(selectableOptions("head", "none", look)).not.toContain("crown");
    expect(selectableOptions("head", "none", { ...look, top: "sprout", face: "none" })).toContain("crown");
    expect(selectableOptions("head", "crown", { ...look, head: "crown" })).toContain("crown");
    expect(selectableOptions("head")).toContain("crown");
  });

  it("are never drawn together for a random appearance", () => {
    const random = vi.spyOn(Math, "random");
    try {
      for (let i = 0; i < 200; i++) {
        random.mockReturnValue(((i * 37) % 200) / 200);
        expect(isCompatible(randomAppearance())).toBe(true);
      }
      const heads = selectableOptions("head");
      const flower = selectableOptions("top").indexOf("flower");
      const crown = heads.indexOf("crown");
      const tops = selectableOptions("top").length;
      random
        .mockReturnValueOnce(0)
        .mockReturnValueOnce(0)
        .mockReturnValueOnce((flower + 0.5) / tops)
        .mockReturnValueOnce((crown + 0.5) / heads.length)
        .mockReturnValue(0);
      const drawn = randomAppearance();
      expect(drawn.top).toBe("flower");
      expect(drawn.head).not.toBe("crown");
    } finally {
      random.mockRestore();
    }
  });
});
