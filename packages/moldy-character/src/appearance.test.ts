import { describe, expect, it, vi } from "vitest";
import { defaultAppearance, parseAppearanceRecord } from "./appearance";

const graphics = vi.hoisted(() => ({ loaded: false }));
vi.mock("three", async (importOriginal) => {
  graphics.loaded = true;
  return importOriginal();
});

const loadedWithAppearance = graphics.loaded;
await import("./index");
const loadedWithRenderer = graphics.loaded;

const agent = "f7194d8e-7730-44bb-90ae-c59490b0ca8b";
const other = "bbbc2d37-d0a3-4484-b89b-c82cb0edf45d";

describe("stored employee appearance", () => {
  it("retains every known choice when a client no longer recognizes an item", () => {
    const appearance = { ...defaultAppearance(agent), shape: "tall", face: "glasses", hand: "retired" };
    const value = { agent_id: agent, can_edit: false, version: 3, appearance };
    expect(parseAppearanceRecord(value, agent).appearance).toEqual({
      ...appearance, hand: defaultAppearance(agent).hand,
    });
  });

  it("retains the reset revision and rejects a record for a different employee", () => {
    const value = { agent_id: agent, can_edit: true, version: 4, appearance: null };
    expect(parseAppearanceRecord(value, agent)).toEqual(value);
    expect(() => parseAppearanceRecord(value, other)).toThrow();
  });

  it("keeps the editor's image ETag and leaves it out for viewers", () => {
    const etag = '"2026-12-20T01:02:03.000004+00:00"';
    const editor = { agent_id: agent, can_edit: true, version: 2, appearance: null, image_etag: etag };
    expect(parseAppearanceRecord(editor, agent).image_etag).toBe(etag);
    const viewer = { agent_id: agent, can_edit: false, version: 2, appearance: null };
    expect(parseAppearanceRecord(viewer, agent)).not.toHaveProperty("image_etag");
  });

  it("loads without the graphics library", () => {
    expect(loadedWithAppearance).toBe(false);
    expect(loadedWithRenderer).toBe(true);
  });
});

const pinnedDefaults = [
  ["00000000-0000-0000-0000-000000000000", "#dba877", "none"],
  ["00000000-0000-0000-0000-000000000003", "#68c9a6", "bowtie"],
  ["ffffffff-ffff-ffff-ffff-ffffffffffff", "#dba877", "none"],
  ["00000000-0000-9e38-17f0-f903fb5f7c15", "#dba877", "none"],
  ["00000000-0001-3c70-2fe1-f207f6bef82a", "#a9bd76", "none"],
  ["00000000-0001-daa8-47d2-eb0bf21e743f", "#b098ce", "bowtie"],
  ["00000000-0002-78e0-5fc3-e40fed7df054", "#68c9a6", "none"],
  ["00000000-0003-1718-77b4-dd13e8dd6c69", "#68c9a6", "bowtie"],
  ["00000000-0003-b550-8fa5-d617e43ce87e", "#b098ce", "bowtie"],
  ["00000000-0004-5388-a796-cf1bdf9c6493", "#a9bd76", "none"],
  ["00000000-0004-f1c0-bf87-c81fdafbe0a8", "#74b8ca", "bowtie"],
  ["00000000-0005-8ff8-d778-c123d65b5cbd", "#b098ce", "none"],
] as const;

describe("default appearance seed", () => {
  it.each(pinnedDefaults)("gives %s the same default as the builder server", (id, tint, neck) => {
    expect(defaultAppearance(id)).toEqual({
      tint, shape: "normal", top: "sprout", head: "none", face: "none", neck, hand: "none",
    });
  });
});
