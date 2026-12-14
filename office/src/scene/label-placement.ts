export type LabelBox = { left: number; top: number; width: number; height: number };
type Anchor = { x: number; y: number; face: LabelBox };
type Placement = LabelBox & { side: "left" | "right" | "above" | "below"; tip: number };

function overlaps(a: LabelBox, b: LabelBox) {
  return a.left < b.left + b.width + 3 && b.left < a.left + a.width + 3 &&
    a.top < b.top + b.height + 3 && b.top < a.top + a.height + 3;
}

// Slide the label along one axis while keeping the tip over its owner. The
// nearest free interval starts at the viewport boundary or a neighbour's edge.
export function placeLabel(
  anchor: Anchor, width: number, height: number,
  viewport: { width: number; height: number }, blocked: readonly LabelBox[],
): Placement | undefined {
  const tip = 6;
  const margin = 4;
  const { x, y, face } = anchor;
  const middle = face.top + face.height / 2;
  const sides = x < viewport.width / 2 ? ["left", "right"] as const : ["right", "left"] as const;
  // Portrait overview stacks desks vertically. Point outward from each row
  // first, leaving the narrow space between neighbours clear.
  const compact = viewport.width < 600 && face.width < 42;
  const order: Placement["side"][] = compact
    ? [sides[0], "above", sides[1], "below"] : ["above", ...sides, "below"];
  for (const side of order) {
    const horizontal = side === "above" || side === "below";
    const axis = horizontal ? x : middle;
    const size = horizontal ? width : height;
    const lo = Math.max(margin, Math.ceil(axis - size + 10));
    const hi = Math.min((horizontal ? viewport.width : viewport.height) - size - margin, Math.floor(axis - 10));
    if (lo > hi) continue;
    // Leave space for the adjacent desk when a request takes two lines.
    const bias = compact && !horizontal && height > 48 ? (side === "left" ? 1 : -1) * (height / 2 - 11) : 0;
    const start = Math.max(lo, Math.min(hi, Math.round(axis - size / 2 - bias)));
    const box: Placement = {
      side, tip: 0, width, height,
      left: horizontal ? start : side === "left" ? Math.floor(face.left - width - tip) : Math.ceil(face.left + face.width + tip),
      top: side === "above" ? Math.round(y) - height - tip :
        side === "below" ? Math.ceil(face.top + face.height + tip + 2) : start,
    };
    if (box.left < margin || box.left + width > viewport.width - margin ||
        box.top < margin || box.top + height > viewport.height - margin) continue;
    const offsets = [start];
    for (const other of blocked) {
      if (horizontal ? box.top >= other.top + other.height + 3 || other.top >= box.top + height + 3
        : box.left >= other.left + other.width + 3 || other.left >= box.left + width + 3) continue;
      const edge = horizontal ? other.left : other.top;
      offsets.push(Math.ceil(edge + (horizontal ? other.width : other.height) + 3), Math.floor(edge - size - 3));
    }
    offsets.sort((a, b) => Math.abs(a - start) - Math.abs(b - start));
    for (const candidate of offsets) {
      if (candidate < lo || candidate > hi) continue;
      if (horizontal) box.left = candidate;
      else box.top = candidate;
      box.tip = Math.round(axis - candidate);
      if (!blocked.some((other) => overlaps(box, other))) return box;
    }
  }
}

// The six desks sometimes project into two narrow rows. Try packing from
// the back as well, without sacrificing any of the priority placements.
export function arrangeLabels<T extends Anchor & { width: number; height: number }>(
  candidates: readonly T[], viewport: { width: number; height: number }, faces: readonly LabelBox[],
) {
  function layout(order: readonly T[]) {
    const blocked = [...faces];
    const placed = new Map<T, Placement>();
    for (const item of order) {
      const box = placeLabel(item, item.width, item.height, viewport, blocked);
      if (box) {
        placed.set(item, box);
        blocked.push(box);
      }
    }
    return placed;
  }
  const priority = layout(candidates);
  if (priority.size === candidates.length) return priority;
  const byRow = layout([...candidates].sort((a, b) => a.y - b.y));
  return byRow.size > priority.size && [...priority.keys()].every((key) => byRow.has(key))
    ? byRow : priority;
}
