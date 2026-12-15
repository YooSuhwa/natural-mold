import { describe, expect, it } from "vitest";
import { arrangeLabels, placeLabel, type LabelBox } from "./label-placement";

const viewport = { width: 1280, height: 800 };
const face = { left: 240, top: 324, width: 40, height: 40 };
const anchor = { x: 260, y: 302, face };

describe("office speech balloons", () => {
  it("slides around a second employee without detaching the pointer", () => {
    const other = { left: 214, top: 250, width: 30, height: 35 };
    const box = placeLabel(anchor, 82, 50, viewport, [face, other])!;
    expect(box.side).toBe("above");
    expect(box.left).toBe(other.left + other.width + 3);
    expect(box.left + box.tip).toBe(anchor.x);
    expect(box.top + box.height).toBeLessThan(anchor.y);
  });

  it("leaves the face clear if there is no room above or beside it", () => {
    const covers = { left: 0, top: 0, width: 1280, height: 363 };
    const box = placeLabel(anchor, 83, 54, viewport, [face, covers])!;
    expect(box.side).toBe("below");
    expect(box.top).toBeGreaterThan(face.top + face.height);
    expect(placeLabel(anchor, 83, 54, viewport, [{ ...covers, height: 800 }])).toBeUndefined();
  });

  it("keeps both requests and all six names in view in the portrait overview", () => {
    const rows = [
      [149, 325, 76, 56], [247, 381, 52, 56], [183, 397, 38, 26],
      [166, 361, 38, 26], [226, 346, 83, 26], [208, 311, 74, 26],
    ];
    const blocked: LabelBox[] = rows.map(([x, y]) => ({ left: x - 10, top: y - 10, width: 20, height: 20 }));
    for (const [i, [x, y, w, h]] of rows.entries()) {
      const box = placeLabel({ x, y: y - 17, face: blocked[i] }, w, h, { width: 390, height: 844 }, blocked)!;
      expect(box.side).toBe(x < 195 ? "left" : "right");
      expect(box.top + box.tip).toBe(y);
      expect(box.left).toBeGreaterThanOrEqual(4);
      expect(box.left + w).toBeLessThanOrEqual(386);
      for (const b of blocked) {
        expect(box.left >= b.left + b.width || box.left + w <= b.left ||
          box.top >= b.top + b.height || box.top + h <= b.top).toBe(true);
      }
      blocked.push(box);
    }
  });

  it("fits the longer English requests on a tablet without dropping a speaker", () => {
    const names = [
      [280, 279, 269, 287, 23, 153, 56], [456, 288, 441, 293, 27, 90, 56],
      [399, 330, 385, 334, 28, 50, 26], [338, 298, 327, 309, 21, 45, 26],
      [392, 269, 383, 276, 19, 63, 39], [334, 244, 324, 252, 22, 68, 39],
    ].map(([x, y, left, top, size, width, height]) =>
      ({ x, y, width, height, face: { left, top, width: size, height: size } }));
    const placed = arrangeLabels(names, { width: 760, height: 800 }, names.map((name) => name.face));
    expect(placed.size).toBe(6);
  });

  it("retains the focused request when only one label can fit", () => {
    const first = { x: 80, y: 68, width: 140, height: 50, face: { left: 70, top: 72, width: 20, height: 20 } };
    const second = { ...first, y: 64 };
    const result = arrangeLabels([first, second], { width: 160, height: 90 }, [first.face]);
    expect([...result.keys()]).toEqual([first]);
  });
});
