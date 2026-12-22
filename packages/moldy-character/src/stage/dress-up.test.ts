import * as T from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { itemSlots, type Appearance } from "../appearance";
import { FakeCanvas, closePage, openPage, renderers } from "./fake-page";

vi.mock("three", async (load) => {
  const { withFakeRenderer } = await import("./fake-page");
  return withFakeRenderer(await load<typeof import("three")>());
});

const { createDressUpStage } = await import("./dress-up");
type Options = Parameters<typeof createDressUpStage>[3];

afterEach(closePage);

const BARE: Appearance = {
  tint: "#7cbcf0", shape: "normal", top: "none", head: "none", face: "none", neck: "none", hand: "none",
};
const DRESSED: Appearance = { ...BARE, top: "sprout", head: "beret", neck: "scarf", hand: "mug" };

function open(look: Appearance, page: Parameters<typeof openPage>[0] = {}, options?: Options, box = { width: 600, height: 760 }) {
  const view = openPage(page);
  const canvas = new FakeCanvas(box);
  const stage = createDressUpStage(canvas as unknown as HTMLCanvasElement, "agent", look, options);
  const [renderer] = renderers;
  const part = (name: string) => renderer.scene!.getObjectByName("wardrobe-" + name)!;
  return {
    ...view,
    canvas,
    stage,
    renderer,
    part,
    worn: () => Object.fromEntries(itemSlots.map((slot) => [slot, part(slot).userData.item])),
    yaw: () => part("head").parent!.parent!.parent!.parent!.rotation.y,
  };
}
const items = ({ top, head, face, neck, hand }: Appearance) => ({ top, head, face, neck, hand });

describe("dressing up", () => {
  it("puts a chosen item on at once and lets it land where it belongs", () => {
    const { stage, run, worn, part } = open(BARE);
    run(0.1);
    stage.show({ ...BARE, head: "beret", hand: "mug" });
    run(1 / 60);
    expect(worn()).toEqual({ ...items(BARE), head: "beret", hand: "mug" });
    const [hat, mug] = [part("head").children[0], part("hand").children[0]];
    const falling = [hat.position.y, mug.position.z, mug.scale.x];
    run(1);
    const landed = [hat.position.y, mug.position.z, mug.scale.x];
    expect(falling[0]).toBeGreaterThan(landed[0]);
    expect(falling[1]).toBeGreaterThan(landed[1]);
    expect(falling[2]).toBeLessThan(landed[2]);

    const rest = open({ ...BARE, head: "beret", hand: "mug" });
    rest.run(0.1);
    const [still, held] = [rest.part("head").children[0], rest.part("hand").children[0]];
    expect(landed).toEqual([still.position.y, held.position.z, held.scale.x]);
  });

  it("changes a whole outfit behind the turn, never in plain sight", () => {
    const { stage, run, worn, yaw } = open(BARE);
    run(0.2);
    stage.show(DRESSED, "swirl");
    run(0.3);
    expect(worn()).toEqual(items(BARE));
    expect(yaw()).toBeGreaterThan(1);
    run(0.12);
    expect(worn()).toEqual(items(DRESSED));
    run(3);
    expect(yaw()).toBeCloseTo(0, 2);
  });

  it("ends on the last outfit when they are asked for faster than it can turn", () => {
    const { stage, run, worn } = open(BARE);
    run(0.2);
    stage.show(DRESSED, "swirl");
    run(0.1);
    stage.show({ ...BARE, head: "chef" }, "swirl");
    expect(worn()).toEqual(items(DRESSED));
    run(0.1);
    stage.show({ ...BARE, face: "glasses" });
    expect(worn()).toEqual({ ...items(BARE), face: "glasses" });
    run(3);
    expect(worn()).toEqual({ ...items(BARE), face: "glasses" });
  });

  it("dresses a new arrival one item at a time", () => {
    const { stage, run, worn } = open(DRESSED);
    stage.arrive(DRESSED);
    const steps: string[] = [];
    for (let i = 0; i < 120; i++) {
      run(1 / 60);
      const step = Object.entries(worn()).filter(([, item]) => item !== "none").map(([slot]) => slot).join("+");
      if (steps.at(-1) !== step) steps.push(step);
    }
    expect(steps).toEqual(["", "head", "head+neck", "head+neck+hand", "top+head+neck+hand"]);
  });

  it("drops the rest of the arrival once another look is chosen", () => {
    const { stage, run, worn } = open(DRESSED);
    stage.arrive(DRESSED);
    run(0.5);
    stage.show(DRESSED);
    expect(worn()).toEqual({ ...items(BARE), head: "beret" });
    stage.show({ ...BARE, face: "glasses" });
    run(3);
    expect(worn()).toEqual({ ...items(BARE), face: "glasses" });
  });

  it("keeps the body and its podium clear of the controls at any size", () => {
    const inset = { top: 30, bottom: 110 };
    for (const [width, height] of [[600, 760], [720, 380], [360, 300], [216, 480]]) {
      const { run, renderer, part } = open(DRESSED, {}, { inset: () => inset }, { width, height });
      run(1);
      const { min, max } = new T.Box3().setFromObject(part("head").parent!, true);
      const corners = [min.x, max.x].flatMap((x) =>
        [min.y, max.y].flatMap((y) => [min.z, max.z].map((z) => new T.Vector3(x, y, z))),
      );
      const rim = Array.from({ length: 24 }, (_, i) =>
        new T.Vector3(1.16, 0, 0).applyAxisAngle(new T.Vector3(0, 1, 0), (i / 24) * Math.PI * 2),
      );
      for (const point of [...corners, ...rim]) {
        const spot = point.project(renderer.camera!);
        const [x, y] = [((spot.x + 1) / 2) * width, ((1 - spot.y) / 2) * height];
        expect(x).toBeGreaterThan(0);
        expect(x).toBeLessThan(width);
        expect(y).toBeGreaterThan(inset.top - 1);
        expect(y).toBeLessThan(height - inset.bottom + 1);
      }
    }
  });
});

describe("turning", () => {
  it("follows the drag, glides on after the release and faces front the short way round", () => {
    const { stage, run, yaw } = open(BARE);
    run(0.1);
    stage.turn(-4);
    run(0.1);
    expect(yaw()).toBeCloseTo(-4, 5);
    stage.release(2);
    run(2);
    const rested = yaw();
    expect(rested).toBeCloseTo(-4 + 2 / 3.2, 1);
    stage.face();
    run(1 / 60);
    expect(yaw()).toBeGreaterThan(0);
    run(3);
    expect(yaw()).toBeCloseTo(0, 3);
  });

  it("turns back to the front when another part is chosen", () => {
    const { stage, run, yaw } = open(BARE);
    stage.nudge(1);
    run(2);
    expect(yaw()).toBeGreaterThan(0.4);
    stage.aim("head");
    run(3);
    expect(yaw()).toBeCloseTo(0.12, 3);
  });
});

describe("resources", () => {
  it("draws nothing while paused but keeps the look it is given", () => {
    const { stage, run, renderer, worn } = open(BARE);
    run(0.2);
    stage.pause(true);
    const draws = renderer.draws;
    stage.show(DRESSED);
    stage.paintGround({ disc: "#ffffff", side: "#eeeeee", shade: 0.1 });
    run(1);
    expect(renderer.loop).toBeNull();
    expect(renderer.draws).toBe(draws);
    expect(worn()).toEqual(items(DRESSED));
    stage.pause(false);
    run(0.1);
    expect(renderer.draws).toBeGreaterThan(draws);
  });

  it("holds still and stops drawing on its own when less motion is asked for", () => {
    const { stage, run, renderer, worn, yaw } = open(BARE, { reducedMotion: true });
    stage.arrive(DRESSED);
    expect(renderer.loop).not.toBeNull();
    run(1 / 60);
    expect(worn()).toEqual(items(DRESSED));
    run(0.2);
    expect(renderer.loop).toBeNull();
    stage.show({ ...BARE, head: "chef" }, "swirl");
    run(1 / 60);
    expect(worn()).toEqual({ ...items(BARE), head: "chef" });
    expect(yaw()).toBe(0);
    run(3);
    expect(renderer.loop).toBeNull();
    stage.nudge(1);
    run(1 / 60);
    expect(yaw()).toBe(0.5);
  });

  it("finishes a turn that is under way when less motion is asked for", () => {
    const { stage, run, motion, worn, yaw } = open(BARE);
    run(0.1);
    stage.show(DRESSED, "swirl");
    run(0.2);
    motion.matches = true;
    motion.dispatch("change");
    run(1 / 60);
    expect(worn()).toEqual(items(DRESSED));
    expect(yaw()).toBe(0);
  });

  it("lowers the resolution only where frames keep coming late", () => {
    const quick = open(BARE);
    quick.run(5);
    expect(quick.renderer.ratio).toBe(2);
    const slow = open(BARE);
    slow.run(10, 0.12);
    expect(slow.renderer.ratio).toBe(0.75);
  });

  it("stops while the context is lost and goes on once it is back", () => {
    const onContextLoss = vi.fn();
    const { canvas, stage, run, renderer } = open(BARE, {}, { onContextLoss });
    run(0.1);
    const preventDefault = vi.fn();
    canvas.dispatch("webglcontextlost", { preventDefault });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(onContextLoss).toHaveBeenLastCalledWith(true);
    const draws = renderer.draws;
    stage.show(DRESSED);
    run(0.5);
    expect(renderer.draws).toBe(draws);
    canvas.dispatch("webglcontextrestored");
    expect(onContextLoss).toHaveBeenLastCalledWith(false);
    run(0.1);
    expect(renderer.draws).toBeGreaterThan(draws);
  });

  it("leaves nothing behind", () => {
    const { canvas, stage, run, renderer, motion, resizers } = open(DRESSED);
    stage.arrive(DRESSED);
    run(0.5);
    expect([canvas.count, motion.count, resizers.size]).toEqual([2, 1, 1]);
    stage.dispose();
    stage.dispose();
    expect([canvas.count, motion.count, resizers.size]).toEqual([0, 0, 0]);
    expect([renderer.disposed, renderer.forcedLoss, renderer.loop]).toEqual([true, true, null]);
    const draws = renderer.draws;
    stage.greet();
    expect(renderer.loop).toBeNull();
    expect(renderer.draws).toBe(draws);
  });
});
