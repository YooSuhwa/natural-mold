import { Box3, BufferGeometry, Group, Mesh, Vector3 } from "three";
import { expect, it, vi } from "vitest";
import { foliage } from "./houseplants";
import { ModelKit } from "./model";

it.each([
  [false, false, 2636, 810, [1.59048, 1.44731, 1.58365]],
  [false, true, 3076, 990, [1.08065, 1.23968, 0.92106]],
  [true, false, 4396, 1530, [1.59048, 2.23596, 1.58365]],
  [true, true, 4836, 1710, [1.0857, 2.02738, 1.04279]],
])("batches stationary plant parts without changing their footprint (%s, %s)", (hanging, upright, triangles, colored, size) => {
  const kit = new ModelKit();
  const make = () => {
    const parent = new Group();
    foliage(kit, parent, hanging, upright);
    const parts: Mesh[] = [];
    parent.traverse((node) => { if (node instanceof Mesh) parts.push(node); });
    const box = new Box3().setFromObject(parent, true);
    const triangles = parts.reduce((sum, part) => sum + (part.geometry.index ?? part.geometry.attributes.position).count / 3, 0);
    const colored = parts.reduce((sum, part) => sum + (part.geometry.attributes.color?.count ?? 0), 0);
    const size = box.getSize(new Vector3()).toArray().map((x) => Number(x.toFixed(5)));
    return { parts, triangles, colored, size };
  };
  try {
    const first = make();
    const second = make();
    expect(first.triangles).toBe(triangles);
    expect(first.colored).toBe(colored);
    first.size.forEach((value, i) => expect(value).toBeCloseTo(size[i], 4));
    expect(first.parts).toHaveLength(hanging ? 5 : 4);
    first.parts.forEach((part, index) => {
      expect(part.geometry).toBe(second.parts[index].geometry);
      expect(part.material).toBe(second.parts[index].material);
      expect(part.castShadow && part.receiveShadow).toBe(true);
    });
  } finally {
    kit.dispose();
  }
});

it.each([
  [false, false, [0.300336, 0.431568, 0.108816], [0.132230, 0.947365, 0.291573]],
  [false, true, [0.234226, 0.353786, 0.137811], [0.285606, 0.725416, 0.626259]],
  [true, false, [0.418117, 0.538762, 0.136785], [0.149653, 0.935579, 0.319837]],
  [true, true, [0.418117, 0.538762, 0.136785], [-0.196756, 0.690207, 0.696349]],
])("keeps the leaf rib color and transformed normal and releases temporary copies (%s, %s)", (hanging, upright, rgb, direction) => {
  const kit = new ModelKit();
  const released = vi.spyOn(BufferGeometry.prototype, "dispose");
  try {
    const parent = new Group();
    foliage(kit, parent, hanging, upright);
    const leaves = parent.children.find((part) => part instanceof Mesh && part.geometry.attributes.color);
    if (!(leaves instanceof Mesh)) throw Error("Missing leaf blades");
    const { color, normal } = leaves.geometry.attributes;
    expect(new Vector3().fromBufferAttribute(color, 45).distanceTo(new Vector3(...rgb))).toBeLessThan(1e-5);
    expect(new Vector3().fromBufferAttribute(normal, 45).distanceTo(new Vector3(...direction))).toBeLessThan(1e-5);
    const count = 2 * ((upright ? 11 : 9) + (hanging ? 8 : 0));
    expect(released).toHaveBeenCalledTimes(count);
    expect(new Set(released.mock.contexts).size).toBe(count);
    for (const part of parent.children) {
      if (part instanceof Mesh) expect(released.mock.contexts).not.toContain(part.geometry);
    }
    foliage(kit, new Group(), hanging, upright);
    expect(released).toHaveBeenCalledTimes(count);
  } finally {
    released.mockRestore();
    kit.dispose();
  }
});

it.each([
  [false, false],
  [false, true],
  [true, false],
  [true, true],
])("keeps each batch on the material its parts were made with (%s, %s)", (hanging, upright) => {
  const kit = new ModelKit();
  try {
    const parent = new Group();
    foliage(kit, parent, hanging, upright);
    const parts: Mesh[] = [];
    parent.traverse((node) => { if (node instanceof Mesh) parts.push(node); });
    expect(new Set(parts.map((part) => part.material)).size).toBe(parts.length);
    for (const part of parts) {
      const material = part.material as { vertexColors: boolean };
      expect(material.vertexColors).toBe(!!part.geometry.attributes.color);
    }
  } finally {
    kit.dispose();
  }
});
