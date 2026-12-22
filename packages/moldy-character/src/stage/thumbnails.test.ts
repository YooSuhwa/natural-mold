import * as T from "three";
import { afterEach, expect, it, vi } from "vitest";
import { appearanceOptions, itemSlots, type Appearance } from "../appearance";
import { avatarBackground } from "../capture";
import { itemsFor } from "../catalog";
import { closePage, openPage, renderers } from "./fake-page";

vi.mock("three", async (load) => {
  const { withFakeRenderer } = await import("./fake-page");
  return withFakeRenderer(await load<typeof import("three")>());
});

const { createThumbnailRig } = await import("./thumbnails");
const { createStage } = await import("./presets");

afterEach(closePage);

function open() {
  const page = openPage();
  const rig = createThumbnailRig();
  const [renderer] = renderers;
  const slot = (name: string) => renderer.scene!.getObjectByName("wardrobe-" + name)!;
  const body = () => slot("head").parent!;
  return {
    ...page,
    rig,
    renderer,
    slot,
    flesh: () => body().children.filter((part) => !part.name.startsWith("wardrobe-")),
  };
}

function edges(subject: T.Object3D, camera: T.Camera) {
  const box = new T.Box3().setFromObject(subject, true);
  const corners = Array.from({ length: 8 }, (_, i) =>
    new T.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).project(camera),
  );
  return Math.max(...corners.flatMap((corner) => [Math.abs(corner.x), Math.abs(corner.y)]));
}

it("fits every item on its own inside the picture, without the body", () => {
  const { rig, renderer, slot, flesh } = open();
  for (const name of itemSlots)
    for (const { id } of itemsFor(name)) {
      void rig.shoot({ part: name, id, tint: "#7cbcf0", alone: true });
      expect(flesh().some((part) => part.visible)).toBe(false);
      const reach = edges(slot(name), renderer.camera!);
      expect(reach, `${name}/${id}`).toBeGreaterThan(0.8);
      expect(reach, `${name}/${id}`).toBeLessThan(0.85);
    }
});

it("shows an empty paw for an empty hand and the body again for the next picture", () => {
  const { rig, flesh } = open();
  void rig.shoot({ part: "hand", id: "none", tint: "#7cbcf0" });
  expect(flesh().map((part) => part.visible)).toEqual([false, false, true]);
  void rig.shoot({ part: "head", id: "beret", tint: "#7cbcf0" });
  expect(flesh().every((part) => part.visible)).toBe(true);
});

it("puts on only the item in the picture", async () => {
  const { rig, slot } = open();
  await rig.shoot({ part: "head", id: "beret", tint: "#7cbcf0" });
  const picture = await rig.shoot({ part: "neck", id: "scarf", tint: "#7cbcf0" });
  expect(itemSlots.map((name) => slot(name).userData.item)).toEqual(["none", "none", "none", "scarf", "none"]);
  expect(picture?.type).toBe("image/webp");
});

it("frames a portrait like the photo that is saved, then clears the backdrop", () => {
  const { rig, renderer, flesh } = open();
  const stage = createStage("avatar", document.createElement("canvas"), {
    manual: true,
    onDemand: true,
    size: { width: 512, height: 512 },
    time: 0.5,
  });
  const saved = renderers[1];
  const view = ({ camera }: typeof saved) => {
    const { left, right, top, bottom, position, quaternion } = camera!;
    return [left, right, top, bottom, ...position, ...quaternion];
  };
  const mug = ({ scene }: typeof saved) =>
    scene!.getObjectByName("wardrobe-hand")!.getWorldPosition(new T.Vector3());
  for (const shape of appearanceOptions.shape) {
    const look: Appearance = { tint: "#f6a3c6", shape, top: "sprout", head: "chef", face: "none", neck: "scarf", hand: "mug" };
    void rig.shoot({ part: "hand", id: "mug", tint: "#7cbcf0" });
    void rig.portrait(look);
    stage.show("agent", look).holdUp(true);
    stage.render();
    view(renderer).forEach((value, index) => expect(value).toBeCloseTo(view(saved)[index], 5));
    expect(mug(renderer).distanceTo(mug(saved))).toBeLessThan(0.02);
    expect(renderer.clear).toEqual([avatarBackground(look.tint), 1]);
    expect(flesh().every((part) => part.visible)).toBe(true);
  }
  void rig.shoot({ part: "head", id: "beret", tint: "#7cbcf0" });
  expect(renderer.clear[1]).toBe(0);
});

it("reports a lost context and gives the context back when it is done", () => {
  const { rig, renderer, canvases } = open();
  const canvas = canvases[0];
  expect(rig.lost).toBe(false);
  canvas.dispatch("webglcontextlost", { preventDefault() {} });
  expect(rig.lost).toBe(true);
  rig.dispose();
  rig.dispose();
  expect(canvas.count).toBe(0);
  expect([renderer.disposed, renderer.forcedLoss]).toEqual([true, true]);
});
