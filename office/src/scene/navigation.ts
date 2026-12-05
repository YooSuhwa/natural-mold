/** Horizontal positions and occupied areas in Three.js world units. */
export type FloorPoint = { x: number; z: number };
export type FloorBox = {
  left: number;
  right: number;
  back: number;
  front: number;
};
export type Occupant = FloorPoint & { radius: number };
export const distance = (a: FloorPoint, b: FloorPoint) =>
  Math.hypot(a.x - b.x, a.z - b.z);

export function bounds(points: readonly FloorPoint[]): FloorBox {
  return {
    left: Math.min(...points.map((p) => p.x)),
    right: Math.max(...points.map((p) => p.x)),
    back: Math.min(...points.map((p) => p.z)),
    front: Math.max(...points.map((p) => p.z)),
  };
}

function nearSegment(
  a: FloorPoint,
  b: FloorPoint,
  x: number,
  z: number,
  radius: number,
) {
  const dx = b.x - a.x,
    dz = b.z - a.z;
  const length = dx * dx + dz * dz;
  const t = length
    ? Math.max(0, Math.min(1, ((x - a.x) * dx + (z - a.z) * dz) / length))
    : 0;
  return (x - a.x - t * dx) ** 2 + (z - a.z - t * dz) ** 2 <= radius ** 2;
}

function crossesBox(
  a: FloorPoint,
  b: FloorPoint,
  left: number,
  right: number,
  back: number,
  front: number,
) {
  let enter = 0,
    exit = 1;
  for (const [origin, delta, min, max] of [
    [a.x, b.x - a.x, left, right],
    [a.z, b.z - a.z, back, front],
  ]) {
    if (delta === 0) {
      if (origin < min || origin > max) return false;
    } else {
      const t1 = (min - origin) / delta,
        t2 = (max - origin) / delta;
      enter = Math.max(enter, Math.min(t1, t2));
      exit = Math.min(exit, Math.max(t1, t2));
      if (enter > exit) return false;
    }
  }
  return true;
}

/** Sweep the entire body disc along the edge, including rounded obstacle corners. */
export function clearPath(
  a: FloorPoint,
  b: FloorPoint,
  radius: number,
  boxes: readonly FloorBox[],
  people: readonly Occupant[] = [],
) {
  for (const { left, right, back, front } of boxes) {
    if (
      Math.max(a.x, b.x) < left - radius ||
      Math.min(a.x, b.x) > right + radius ||
      Math.max(a.z, b.z) < back - radius ||
      Math.min(a.z, b.z) > front + radius
    )
      continue;
    if (
      crossesBox(a, b, left - radius, right + radius, back, front) ||
      crossesBox(a, b, left, right, back - radius, front + radius) ||
      nearSegment(a, b, left, back, radius) ||
      nearSegment(a, b, left, front, radius) ||
      nearSegment(a, b, right, back, radius) ||
      nearSegment(a, b, right, front, radius)
    )
      return false;
  }
  return !people.some((p) => nearSegment(a, b, p.x, p.z, p.radius + radius));
}

const step = 0.2;
const offsets = [-1, 0, 1].flatMap((dx) =>
  [-1, 0, 1].filter((dz) => dx || dz).map((dz) => [dx, dz]),
);

/** A* between exact endpoints. A sealed destination never produces a direct fallback. */
export function findRoute(
  start: FloorPoint,
  goal: FloorPoint,
  radius: number,
  boxes: readonly FloorBox[],
  limits: FloorBox,
  people: readonly Occupant[] = [],
): FloorPoint[] | null {
  const inside = (p: FloorPoint) =>
    p.x >= limits.left + radius &&
    p.x <= limits.right - radius &&
    p.z >= limits.back + radius &&
    p.z <= limits.front - radius;
  const clear = (a: FloorPoint, b: FloorPoint) =>
    clearPath(a, b, radius, boxes, people);
  if (
    !inside(start) ||
    !inside(goal) ||
    !clear(start, start) ||
    !clear(goal, goal)
  )
    return null;
  if (clear(start, goal)) return [goal];
  const width = Math.ceil((limits.right - limits.left) / step) + 1;
  const key = (x: number, z: number) => x + width * z;
  const cell = (x: number, z: number) => ({
    x: limits.left + x * step,
    z: limits.back + z * step,
  });
  type Node = {
    x: number;
    z: number;
    point: FloorPoint;
    cost: number;
    score: number;
    previous?: Node;
  };
  const open: Node[] = [];
  const best = new Map<number, number>();
  function visit(
    x: number,
    z: number,
    point: FloorPoint,
    cost: number,
    previous?: Node,
  ) {
    const index = key(x, z);
    if (cost >= (best.get(index) ?? Infinity)) return;
    best.set(index, cost);
    const node = {
      x,
      z,
      point,
      cost,
      score: cost + distance(point, goal),
      previous,
    };
    // Descending priority, so the next node can be removed from the tail.
    let low = 0,
      high = open.length;
    while (low < high) {
      const mid = (low + high) >>> 1;
      if (open[mid].score > node.score) low = mid + 1;
      else high = mid;
    }
    open.splice(low, 0, node);
  }
  const sx = Math.round((start.x - limits.left) / step),
    sz = Math.round((start.z - limits.back) / step);
  for (const [dx, dz] of [[0, 0], ...offsets]) {
    const x = sx + dx,
      z = sz + dz,
      p = cell(x, z);
    if (inside(p) && clear(start, p)) visit(x, z, p, distance(start, p));
  }
  while (open.length) {
    const node = open.pop()!;
    if (best.get(key(node.x, node.z)) !== node.cost) continue;
    if (clear(node.point, goal)) {
      const path = [goal];
      for (let at: Node | undefined = node; at; at = at.previous)
        path.push(at.point);
      path.reverse();
      const smooth: FloorPoint[] = [];
      let from = start;
      for (let i = 0; i < path.length; ) {
        let far = i;
        while (far + 1 < path.length && clear(from, path[far + 1])) far++;
        from = path[far];
        smooth.push(from);
        i = far + 1;
      }
      return smooth;
    }
    for (const [dx, dz] of offsets) {
      const x = node.x + dx,
        z = node.z + dz,
        p = cell(x, z),
        cost = node.cost + Math.hypot(dx, dz) * step;
      if (
        inside(p) &&
        cost < (best.get(key(x, z)) ?? Infinity) &&
        clear(node.point, p)
      )
        visit(x, z, p, cost, node);
    }
  }
  return null;
}

/** True when two swept discs share any part of two route segments. */
export function sharePassage(
  a: FloorPoint,
  b: FloorPoint,
  c: FloorPoint,
  d: FloorPoint,
  gap: number,
) {
  const side = (p: FloorPoint, q: FloorPoint, r: FloorPoint) =>
    (q.x - p.x) * (r.z - p.z) - (q.z - p.z) * (r.x - p.x);
  if (side(a, b, c) * side(a, b, d) < 0 && side(c, d, a) * side(c, d, b) < 0)
    return true;
  return (
    nearSegment(a, b, c.x, c.z, gap) ||
    nearSegment(a, b, d.x, d.z, gap) ||
    nearSegment(c, d, a.x, a.z, gap) ||
    nearSegment(c, d, b.x, b.z, gap)
  );
}
