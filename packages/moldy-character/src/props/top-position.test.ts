import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { appearanceOptions, defaultAppearance } from "../appearance";
import { itemsFor } from "../catalog";
import { MoldyKit } from "../kit";
import { createEmployee } from "../character/model";
import { bodyDimensions } from "../character/shape";
import { radiusAt } from "../character/surface";
import { TOP_SLOT_Y } from "./recipe-adapter";

const SWAY = [-0.27, -0.135, 0, 0.135, 0.27];
const OPEN_TOP = ["none", "headphones", "ribbon", "silk-alice"];
const BANDS = ["headphones", "silk-alice"];
const CROWN_GAP = 0.02;
const UNSEATED = ["crown", "party"];
const BASE_REACH = 0.05;
const RISE = 0.008;
const CELL = 0.02;
const Z = new T.Vector3(0, 0, 1);
type Top = (typeof appearanceOptions.top)[number];
type Head = (typeof appearanceOptions.head)[number];
type Shape = (typeof appearanceOptions.shape)[number];

beforeEach(() => {
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", { createElement: () => ({ width: 0, height: 0, getContext: () => paint }) });
});
afterEach(() => vi.unstubAllGlobals());

const DOME = Array.from({ length: 2001 }, (_, i) => {
  const y = 1 - i * 0.00024;
  return { y, radius: radiusAt(y) };
});

function domeHeight(distance: number) {
  if (distance >= radiusAt(0.52)) return -Infinity;
  let [low, high] = [0, DOME.length - 1];
  while (low < high) {
    const middle = (low + high) >> 1;
    if (DOME[middle].radius >= distance) high = middle;
    else low = middle + 1;
  }
  return DOME[low].y;
}

function hatSurface(root: T.Object3D, toBody: T.Matrix4) {
  const cells = new Map<string, T.Triangle[]>();
  root.traverse((node) => {
    if (!(node instanceof T.Mesh)) return;
    const position = node.geometry.getAttribute("position");
    const index = node.geometry.index;
    const toNode = node.matrixWorld.clone().premultiply(toBody);
    const count = index ? index.count : position.count;
    const corner = (at: number) => new T.Vector3().fromBufferAttribute(position, index ? index.getX(at) : at).applyMatrix4(toNode);
    for (let at = 0; at + 2 < count; at += 3) {
      const triangle = new T.Triangle(corner(at), corner(at + 1), corner(at + 2));
      const { a, b, c } = triangle;
      for (let i = Math.floor(Math.min(a.x, b.x, c.x) / CELL); i <= Math.floor(Math.max(a.x, b.x, c.x) / CELL); i++)
        for (let j = Math.floor(Math.min(a.z, b.z, c.z) / CELL); j <= Math.floor(Math.max(a.z, b.z, c.z) / CELL); j++) {
          const key = i + "," + j;
          const list = cells.get(key);
          if (list) list.push(triangle);
          else cells.set(key, [triangle]);
        }
    }
  });
  function crossings(x: number, z: number) {
    const heights: number[] = [];
    for (const { a, b, c } of cells.get(Math.floor(x / CELL) + "," + Math.floor(z / CELL)) ?? []) {
      const det = (b.z - c.z) * (a.x - c.x) + (c.x - b.x) * (a.z - c.z);
      if (Math.abs(det) < 1e-12) continue;
      const u = ((b.z - c.z) * (x - c.x) + (c.x - b.x) * (z - c.z)) / det;
      const v = ((c.z - a.z) * (x - c.x) + (a.x - c.x) * (z - c.z)) / det;
      if (u >= 0 && v >= 0 && u + v <= 1) heights.push(u * a.y + v * b.y + (1 - u - v) * c.y);
    }
    return heights;
  }
  function top(x: number, z: number) {
    return Math.max(domeHeight(Math.hypot(x, z)), ...crossings(x, z));
  }
  function nearest(point: T.Vector3) {
    let distance = Infinity;
    const [i, j] = [Math.floor(point.x / CELL), Math.floor(point.z / CELL)];
    const closest = new T.Vector3();
    for (let di = -3; di <= 3; di++)
      for (let dj = -3; dj <= 3; dj++)
        for (const triangle of cells.get(i + di + "," + (j + dj)) ?? [])
          distance = Math.min(distance, triangle.closestPointToPoint(point, closest).distanceTo(point));
    return distance;
  }
  function depth(point: T.Vector3) {
    const above = crossings(point.x, point.z).filter((y) => y > point.y);
    if (above.length % 2 === 0) return -Infinity;
    return Math.min(Math.min(...above) - point.y, nearest(point));
  }
  return { top, depth };
}

function wearer(shape: Shape) {
  const kit = new MoldyKit();
  const scene = new T.Group();
  const look = { ...defaultAppearance("top-check"), shape };
  const moldy = createEmployee(kit, scene, "top-check", look, { clock: () => 0, reducedMotion: () => true });
  const { widthScale, heightScale } = bodyDimensions(shape);
  moldy.root.scale.set(widthScale, heightScale, widthScale);
  const slot = moldy.root.getObjectByName("wardrobe-top")!;
  const body = slot.parent!;
  function headband(head: Head) {
    if (head === "silk-alice") {
      const ribbon = moldy.root.getObjectByName("wardrobe-head")!;
      const surface = hatSurface(ribbon, body.matrixWorld.clone().invert());
      return { top: new T.Box3().setFromObject(ribbon).applyMatrix4(body.matrixWorld.clone().invert()).max.y, depth: surface.depth };
    }
    let band: T.Mesh<T.TorusGeometry> | undefined;
    moldy.root.getObjectByName("wardrobe-head")!.traverse((node) => {
      if (node instanceof T.Mesh && node.geometry instanceof T.TorusGeometry) band = node;
    });
    if (!band) return null;
    const { radius, tube } = band.geometry.parameters;
    const toBand = body.matrixWorld.clone().premultiply(band.matrixWorld.clone().invert());
    const top = new T.Box3().setFromObject(band).applyMatrix4(body.matrixWorld.clone().invert()).max.y;
    function depth(point: T.Vector3) {
      const local = point.clone().applyMatrix4(toBand);
      if (local.y < 0 || Math.abs(local.z) >= tube) return -Infinity;
      return radius + Math.sqrt(tube * tube - local.z * local.z) - Math.hypot(local.x, local.y);
    }
    return { top, depth };
  }
  function measure(top: Top, head: Head) {
    moldy.setAppearance({ ...look, top, head });
    scene.updateMatrixWorld(true);
    const band = headband(head);
    const surface = hatSurface(moldy.root.getObjectByName("wardrobe-head")!, body.matrixWorld.clone().invert());
    const clouds = SWAY.map((angle) => {
      moldy.swaySprout(angle);
      moldy.update(0);
      scene.updateMatrixWorld(true);
      const toBody = body.matrixWorld.clone().invert();
      const points: T.Vector3[] = [];
      slot.traverse((node) => {
        if (!(node instanceof T.Mesh)) return;
        const position = node.geometry.getAttribute("position");
        const toSlot = node.matrixWorld.clone().premultiply(toBody);
        for (let i = 0; i < position.count; i++) points.push(new T.Vector3().fromBufferAttribute(position, i).applyMatrix4(toSlot));
      });
      const pivot = slot.position;
      const base = points.filter((point) => point.distanceTo(pivot) <= BASE_REACH);
      const sink = base.length ? Math.min(...base.map((point) => point.y - surface.top(point.x, point.z))) : NaN;
      const share = BANDS.includes(head) ? points.filter((point) => surface.depth(point) > -Infinity).length / points.length : 0;
      return { points, band: band && Math.max(...points.map(band.depth)), base: sink, share };
    });
    const pivot = slot.position.clone();
    const rest = clouds[SWAY.indexOf(0)].points;
    const poses = clouds.map(({ points, band: seat, base, share }, index) => {
      const box = new T.Box3().setFromPoints(points);
      const expected = new T.Box3().setFromPoints(rest.map((point) => point.clone().sub(pivot).applyAxisAngle(Z, SWAY[index]).add(pivot)));
      const finite = points.every((point) => Number.isFinite(point.x) && Number.isFinite(point.y) && Number.isFinite(point.z));
      const sink = Math.max(...points.map((point) => domeHeight(Math.hypot(point.x, point.z)) - point.y));
      return { box, expected, sink, seat, base, share, lowest: box.min.y - slot.position.y, finite };
    });
    return { poses, bandTop: band?.top ?? NaN, recipe: (slot.children[0] as T.Mesh | undefined)?.name ?? "" };
  }
  return {
    measure,
    dispose() {
      moldy.dispose();
      kit.dispose();
    },
  };
}

describe("top props", () => {
  const office = itemsFor("top").filter((item) => item.source === "office").map((item) => item.id as Top);
  const studio = itemsFor("top").filter((item) => item.source === "studio").map((item) => item.id as Top);
  const heads = appearanceOptions.head;

  it("checks the ported top props on every office and studio hat", () => {
    expect(studio.length).toBeGreaterThan(0);
    expect(heads).toEqual(expect.arrayContaining(itemsFor("head").filter((item) => item.source === "studio").map((item) => item.id)));
    expect(TOP_SLOT_Y).toBe(0.97);
  });

  it.each(appearanceOptions.shape)("keeps every ported top prop as close to the head or hat as the office ones while it sways on %s", (shape) => {
    const { measure, dispose } = wearer(shape);
    const bandShare = Math.max(...studio.flatMap((top) => measure(top, "headphones").poses.map((pose) => pose.share)));
    expect(bandShare).toBeGreaterThan(0);
    for (const head of heads) {
      const reference = office.map((top) => measure(top, head).poses);
      const sinkLimit = Math.max(...reference.flat().map((pose) => pose.sink)) + 0.005;
      const lowLimit = Math.min(...reference.flat().map((pose) => pose.lowest)) - 0.005;
      for (const top of studio) {
        const { poses, bandTop, recipe } = measure(top, head);
        const label = shape + " " + head + " " + top;
        expect(recipe, label).toBe("prop-recipe:top/" + top);
        for (const pose of poses) {
          expect(pose.finite, label).toBe(true);
          if ((!OPEN_TOP.includes(head) && !UNSEATED.includes(head)) || head === "headphones")
            expect(pose.base, label).toBeLessThanOrEqual(0);
          if (OPEN_TOP.includes(head)) expect(pose.sink, label).toBeLessThanOrEqual(sinkLimit);
          if (BANDS.includes(head)) expect(pose.seat, label).toBeLessThanOrEqual(CROWN_GAP - lowLimit);
          if (head === "silk-alice") expect(pose.share, label).toBeLessThanOrEqual(bandShare);
          if (head === "headphones") expect(pose.box.min.y, label).toBeLessThanOrEqual(bandTop + 0.005);
          else if (!OPEN_TOP.includes(head)) expect(pose.lowest, label).toBeGreaterThanOrEqual(lowLimit);
          const drift = Math.max(...[...pose.box.min.toArray(), ...pose.box.max.toArray()].map((value, axis) => Math.abs(value - [...pose.expected.min.toArray(), ...pose.expected.max.toArray()][axis])));
          expect(drift, label).toBeLessThan(1e-4);
        }
        if (head === "headphones") expect(Math.min(...poses.map((pose) => pose.box.min.y)), label).toBeLessThanOrEqual(bandTop);
        else if (OPEN_TOP.includes(head)) expect(Math.min(...poses.map((pose) => pose.sink)), label).toBeGreaterThanOrEqual(0);
        else expect(Math.min(...poses.map((pose) => pose.lowest)), label).toBeLessThanOrEqual(CROWN_GAP);
      }
    }
    dispose();
  }, 60_000);

  it.each(appearanceOptions.shape)("seats every top prop on the studio hats as deep as on the office hats on %s", (shape) => {
    const { measure, dispose } = wearer(shape);
    const seated = itemsFor("head").filter((item) => item.source === "office" && !OPEN_TOP.includes(item.id) && !UNSEATED.includes(item.id)).map((item) => item.id as Head);
    const covered = itemsFor("head").filter((item) => item.source === "studio" && !OPEN_TOP.includes(item.id)).map((item) => item.id as Head);
    expect(seated.length).toBeGreaterThan(3);
    expect(covered.length).toBeGreaterThan(0);
    for (const top of [...office, ...studio]) {
      const reference = seated.flatMap((head) => measure(top, head).poses.map((pose) => pose.base));
      expect(reference.every(Number.isFinite), shape + " " + top).toBe(true);
      const [low, high] = [Math.min(...reference) - 0.005, Math.max(...reference) + 0.005];
      for (const head of covered)
        for (const { base } of measure(top, head).poses) {
          const label = shape + " " + head + " " + top;
          expect(base, label).toBeGreaterThanOrEqual(low);
          expect(base, label).toBeLessThanOrEqual(Math.min(0, office.includes(top) ? high : high + RISE));
        }
    }
    dispose();
  }, 120_000);
});
