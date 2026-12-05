import * as T from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  appearanceOptions,
  defaultAppearance,
} from "@moldy/room-client/appearance";
import { ModelKit } from "../../scene/model";
import { createWardrobe } from "./wardrobe";
import { bodyDimensions } from "./shape";

afterEach(() => vi.unstubAllGlobals());

describe("employee wardrobe", () => {
  it("fits each selectable item to the scaled body and leaves its neighbours mounted", () => {
    vi.stubGlobal("document", {
      createElement: () => ({ getContext: () => ({ fillRect() {} }) }),
    });
    const kit = new ModelKit();
    const base = defaultAppearance("example");
    const body = new T.Group();
    const wardrobe = createWardrobe(kit, body);
    for (const shape of appearanceOptions.shape) {
      const { widthScale, heightScale } = bodyDimensions(shape);
      body.scale.set(widthScale, heightScale, widthScale);
      for (const name of ["top", "head", "neck", "face", "hand"] as const) {
        for (const item of appearanceOptions[name]) {
          wardrobe.apply({ ...base, shape, [name]: item });
          const slot = body.getObjectByName("wardrobe-" + name)!;
          expect(slot.userData.item).toBe(item);
          if (item === "none") {
            expect(slot.children).toHaveLength(0);
            continue;
          }
          expect(slot.children).toHaveLength(1);
          const box = new T.Box3().setFromObject(slot, true);
          expect(box.isEmpty()).toBe(false);
          expect([...box.min, ...box.max].every(Number.isFinite)).toBe(true);
          const accessory = slot.children[0];
          wardrobe.apply({ ...base, shape, [name]: item, tint: "#ffcc11" });
          expect(slot.children[0]).toBe(accessory);
        }
      }
    }
    wardrobe.dispose();
    kit.dispose();
  });

  it("reattaches the latest wearable after both hands finish an action, releasing a replaced cushion", () => {
    const kit = new ModelKit();
    const body = new T.Group();
    const wardrobe = createWardrobe(kit, body);
    const base = defaultAppearance("example");
    wardrobe.apply({ ...base, hand: "pea-pod-cushion" });
    const right = body.getObjectByName("wardrobe-hand")!;
    const fabric = right.children[0].children[0] as T.Mesh<
      T.BufferGeometry,
      T.MeshPhysicalMaterial
    >;
    const disposeFabric = vi.spyOn(fabric.geometry, "dispose");
    const disposeTexture = vi.spyOn(fabric.material.bumpMap!, "dispose");
    wardrobe.setHandOccupied(true);
    const contact = new T.Vector3(0.2, 0.65, 0.85);
    wardrobe.moveHand(contact);
    expect(right.position.equals(contact)).toBe(true);
    wardrobe.apply({ ...base, hand: "leaf-coaster" });
    expect(disposeFabric).toHaveBeenCalledOnce();
    expect(disposeTexture).toHaveBeenCalledOnce();
    expect(right.visible).toBe(false);
    wardrobe.setHandOccupied(false);
    expect(right.visible).toBe(true);
    expect(right.children.map((child) => child.name)).toEqual(["leaf-coaster"]);
    wardrobe.dispose();
    kit.dispose();
  });
});
