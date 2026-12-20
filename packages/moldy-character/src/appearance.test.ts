import { describe, expect, it, vi } from "vitest";
import { defaultAppearance, parseAppearanceRecord } from "./appearance";

const graphics = vi.hoisted(() => ({ loaded: false }));
vi.mock("three", async (importOriginal) => {
  graphics.loaded = true;
  return importOriginal();
});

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

  it("loads without the graphics library", async () => {
    await import("./appearance");
    expect(graphics.loaded).toBe(false);
    await import("./index");
    expect(graphics.loaded).toBe(true);
  });
});
