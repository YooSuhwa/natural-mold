import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { CAPTURE_VERSION } from "../src/capture";
import { captureVersion, messageProblems } from "./generate.mjs";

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

