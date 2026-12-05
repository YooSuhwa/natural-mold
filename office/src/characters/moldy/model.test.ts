import { describe, expect, it } from "vitest";
import { defaultLook } from "./model";

describe("default employee appearance", () => {
  it("reproduces a roster member’s appearance after a reorder or re-entry", () => {
    const ids = [
      "a1f058d4-2e3d-4d63-98a9-030a7a3d660e",
      "ef9cf800-4bfa-4a09-9920-abc26ac8a9ce",
    ];
    const initial = ids.map(defaultLook);
    expect([...ids].reverse().map(defaultLook).reverse()).toEqual(initial);
    expect(initial.every((look) => /^#[a-f0-9]{6}$/.test(look.tint))).toBe(
      true,
    );
  });
});
