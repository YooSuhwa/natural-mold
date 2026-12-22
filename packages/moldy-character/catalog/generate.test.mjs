import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { defaultAppearance } from "../src/appearance";
import { CAPTURE_VERSION } from "../src/capture";
import {
  captureVersion,
  DEFAULT_LOOK_CHOICES,
  defaultLooks,
  incompatible,
  messageProblems,
  renderPython,
  renderTypeScript,
  validate,
} from "./generate.mjs";

const item = (slot, id, ko) => ({ slot, id, ko, en: ko + " en" });
const catalogOf = (...items) => ({ shapes: [], slots: [...new Set(items.map((entry) => entry.slot))].map((slot) => ({ slot, none: "first" })), items });

describe("office message check", () => {
  it("compares names by slot and id so the same id in two slots can differ", () => {
    const catalog = catalogOf(item("face", "stage-mic", "헤드 마이크"), item("hand", "stage-mic", "무대 마이크"));
    const names = (face, hand) => ({ items: { face: { none: "없음", "stage-mic": face }, hand: { none: "없음", "stage-mic": hand } } });
    expect(
      messageProblems(catalog, {
        ko: names("헤드 마이크", "무대 마이크"),
        en: names("헤드 마이크 en", "무대 마이크 en"),
      }),
    ).toEqual([]);
    expect(
      messageProblems(catalog, {
        ko: names("무대 마이크", "무대 마이크"),
        en: names("헤드 마이크 en", "무대 마이크 en"),
      }),
    ).toEqual(['ko face/stage-mic: message "무대 마이크", catalog "헤드 마이크"']);
  });

  it("reports an item or a choice that has no message", () => {
    const catalog = { ...catalogOf(item("neck", "bell", "방울")), shapes: ["normal"] };
    expect(
      messageProblems(catalog, {
        ko: { items: { shape: { normal: "기본" } } },
        en: { items: { shape: {}, neck: { none: "None", bell: "방울 en" } } },
      }),
    ).toEqual([
      "en shape/normal: message missing",
      "ko neck/none: message missing",
      'ko neck/bell: message undefined, catalog "방울"',
    ]);
  });

  it("reports a message left for an item or slot that is no longer listed", () => {
    const catalog = catalogOf(item("neck", "bell", "방울"));
    const names = { items: { neck: { none: "없음", bell: "방울", scarf: "목도리" }, cape: { red: "망토" } } };
    expect(messageProblems(catalog, { ko: names, en: { items: { neck: { none: "None", bell: "방울 en" } } } })).toEqual([
      "ko neck/scarf: message extra",
      "ko cape: message slot extra",
    ]);
  });
});

describe("capture version", () => {
  it("reads the package constant and refuses a source without it", () => {
    expect(captureVersion(readFileSync(new URL("../src/capture.ts", import.meta.url), "utf8"))).toBe(CAPTURE_VERSION);
    expect(captureVersion("export const CAPTURE_VERSION = 7;\n")).toBe(7);
    expect(() => captureVersion("export const CAPTURE_VERSION = 0;\n")).toThrow("CAPTURE_VERSION");
    expect(() => captureVersion("const CAPTURE_VERSION = 2;\n")).toThrow("CAPTURE_VERSION");
  });

  it("writes the same value into the backend catalog", () => {
    const backend = readFileSync(new URL("../../../backend/app/schemas/office_appearance_catalog.py", import.meta.url), "utf8");
    expect(backend).toContain("CAPTURE_VERSION: Final = " + CAPTURE_VERSION + "\n");
  });
});


describe("incompatible pairs", () => {
  const listed = (items) => ({
    shapes: ["normal"],
    slots: ["top", "head", "face", "neck", "hand"].map((slot) => ({ slot, none: "first" })),
    tints: ["#5fd6b4"],
    employeeTints: ["#68c9a6"],
    items: items.map(([slot, id, others]) => ({
      slot,
      id,
      ko: id,
      en: id,
      category: "office",
      source: "office",
      review: null,
      ...(others && { incompatible: others }),
    })),
  });

  it("accepts pairs listed on both items and writes them to both generated files", () => {
    const catalog = listed([
      ["top", "sprout", ["head/crown"]],
      ["head", "crown", ["top/sprout", "face/glasses"]],
      ["face", "glasses", ["head/crown"]],
    ]);
    expect(() => validate(catalog, [])).not.toThrow();
    expect(incompatible(catalog)).toEqual({
      "top/sprout": ["head/crown"],
      "head/crown": ["face/glasses", "top/sprout"],
      "face/glasses": ["head/crown"],
    });
    expect(renderTypeScript(catalog)).toContain(
      'export const INCOMPATIBLE: Readonly<Record<string, readonly string[]>> = {\n  "top/sprout": ["head/crown"],\n  "head/crown": ["face/glasses", "top/sprout"],\n',
    );
    expect(renderPython(catalog, 1)).toContain(
      'INCOMPATIBLE: Final[dict[str, tuple[str, ...]]] = {\n    "top/sprout": ("head/crown",),\n    "head/crown": ("face/glasses", "top/sprout"),\n',
    );
  });

  it("writes empty tables when no item has pairs", () => {
    const catalog = listed([["top", "sprout"]]);
    expect(renderTypeScript(catalog)).toContain("export const INCOMPATIBLE: Readonly<Record<string, readonly string[]>> = {};\n");
    expect(renderPython(catalog, 1)).toContain("INCOMPATIBLE: Final[dict[str, tuple[str, ...]]] = {}\n");
  });

  it("refuses a pair missing on the other item, an unknown item, the same slot and duplicates", () => {
    expect(() => validate(listed([["top", "sprout", ["head/crown"]], ["head", "crown"]]), [])).toThrow(
      "top/sprout: incompatible head/crown does not list top/sprout back",
    );
    expect(() => validate(listed([["top", "sprout", ["head/tiara"]]]), [])).toThrow("head/tiara is not a listed slot/id");
    expect(() => validate(listed([["top", "sprout", ["top/flower"]], ["top", "flower", ["top/sprout"]]]), [])).toThrow(
      "is in the same slot",
    );
    expect(() =>
      validate(listed([["top", "sprout", ["head/crown", "head/crown"]], ["head", "crown", ["top/sprout"]]]), []),
    ).toThrow("incompatible has duplicates");
    expect(() => validate(listed([["top", "sprout", "head/crown"]]), [])).toThrow("must be a list of slot/id");
  });

  it("lists every look the default appearance can make", () => {
    const made = new Set();
    for (let i = 0; i < 300; i++) {
      const { tint, shape, ...items } = defaultAppearance("agent-" + i);
      expect(tint).toMatch(/^#[0-9a-f]{6}$/);
      expect(shape).toBe("normal");
      for (const [slot, value] of Object.entries(items)) expect(DEFAULT_LOOK_CHOICES[slot], slot).toContain(value);
      made.add(JSON.stringify(items));
    }
    expect([...made].sort()).toEqual(defaultLooks().map((look) => JSON.stringify(look)).sort());
  });

  it("refuses a pair that a default look would wear", () => {
    expect(() => validate(listed([["top", "sprout", ["neck/bowtie"]], ["neck", "bowtie", ["top/sprout"]]]), [])).toThrow(
      "default look wears top/sprout with neck/bowtie",
    );
    expect(() => validate(listed([["top", "sprout", ["neck/scarf"]], ["neck", "scarf", ["top/sprout"]]]), [])).not.toThrow();
  });
});
