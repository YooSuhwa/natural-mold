import { mouthHeight, radiusAt } from "../character/surface";
import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultAppearance } from "../appearance";
import { ARM_LENGTH, ARM_ROWS, ARM_SIDES, armSpan } from "../character/jelly-hand";
import { bodyDimensions } from "../character/shape";
import { MoldyKit } from "../kit";

const renderers = vi.hoisted(() => [] as FakeRenderer[]);

interface FakeRenderer {
  params: { failIfMajorPerformanceCaveat?: boolean };
  ratio: number;
  lost: boolean;
  loop: unknown;
  starts: number;
  draws: number;
  disposed: boolean;
  forcedLoss: boolean;
  clear: [unknown, number][];
  scene: T.Scene | null;
  camera: T.OrthographicCamera | null;
}

vi.mock("three", async (load) => {
  const real = await load<typeof import("three")>();
  class WebGLRenderer implements FakeRenderer {
    ratio = 1;
    lost = false;
    loop: unknown = null;
    starts = 0;
    draws = 0;
    disposed = false;
    forcedLoss = false;
    shadowMap = { enabled: false, type: 0 };
    toneMapping = 0;
    toneMappingExposure = 1;
    constructor(readonly params: { failIfMajorPerformanceCaveat?: boolean }) {
      renderers.push(this);
    }
    clear: [unknown, number][] = [];
    scene: T.Scene | null = null;
    camera: T.OrthographicCamera | null = null;
    setClearColor(color: unknown, alpha: number) {
      this.clear.push([color, alpha]);
    }
    setPixelRatio(ratio: number) {
      this.ratio = ratio;
    }
    setSize() {}
    setAnimationLoop(loop: unknown) {
      if (loop && !this.loop) this.starts++;
      this.loop = loop;
    }
    render(scene: T.Scene, camera: T.OrthographicCamera) {
      this.draws++;
      this.scene = scene;
      this.camera = camera;
    }
    getContext() {
      return { isContextLost: () => this.lost };
    }
    dispose() {
      this.disposed = true;
    }
    forceContextLoss() {
      this.forcedLoss = true;
    }
  }
  return { ...real, WebGLRenderer };
});

const { createStage } = await import("./presets");
const { AVATAR_FRAMING } = await import("./avatar-camera");
const { HOLD_UP } = await import("../motion/hold-up");

it("frames avatars with the margins recorded in ADR-040", () => {
  expect(AVATAR_FRAMING).toEqual({ topMargin: 0.06, mouthAboveCenter: 0, minHalfHeight: 0.8 });
});

class Listeners {
  readonly active = new Map<string, Set<EventListener>>();
  addEventListener(type: string, listener: EventListener) {
    if (!this.active.has(type)) this.active.set(type, new Set());
    this.active.get(type)!.add(listener);
  }
  removeEventListener(type: string, listener: EventListener) {
    this.active.get(type)?.delete(listener);
  }
  dispatch(type: string, event: object = {}) {
    for (const listener of this.active.get(type) ?? []) listener(event as Event);
  }
  count() {
    return [...this.active.values()].reduce((sum, set) => sum + set.size, 0);
  }
}

let page: Listeners;
let motion: Listeners;
let observers: { observed: number; disconnected: number }[];

beforeEach(() => {
  renderers.length = 0;
  page = new Listeners();
  motion = new Listeners();
  observers = [];
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", {
    hidden: false,
    createElement: () => ({ width: 0, height: 0, getContext: () => paint }),
    addEventListener: page.addEventListener.bind(page),
    removeEventListener: page.removeEventListener.bind(page),
  });
  vi.stubGlobal("window", {
    devicePixelRatio: 2,
    matchMedia: () => ({
      matches: false,
      addEventListener: motion.addEventListener.bind(motion),
      removeEventListener: motion.removeEventListener.bind(motion),
    }),
  });
  vi.stubGlobal(
    "ResizeObserver",
    class {
      state = { observed: 0, disconnected: 0 };
      constructor() {
        observers.push(this.state);
      }
      observe() {
        this.state.observed++;
      }
      disconnect() {
        this.state.disconnected++;
      }
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

function fakeCanvas() {
  const events = new Listeners();
  const canvas = Object.assign(events, {
    getBoundingClientRect: () => ({ width: 320, height: 320 }),
  });
  return { canvas: canvas as unknown as HTMLCanvasElement, events };
}

describe("editor stage", () => {
  it("removes every listener and observer it added and leaves a borrowed kit and environment alone", () => {
    const { canvas, events } = fakeCanvas();
    const kit = new MoldyKit();
    const environment = new T.Texture();
    const released = vi.fn();
    environment.addEventListener("dispose", released);
    const kitDispose = vi.spyOn(kit, "dispose");
    for (let round = 0; round < 3; round++) {
      const stage = createStage("editor", canvas, { kit, environment });
      stage.show("agent");
      expect(events.count()).toBe(2);
      expect(page.count()).toBe(1);
      expect(motion.count()).toBe(1);
      stage.dispose();
      stage.dispose();
      expect(events.count()).toBe(0);
      expect(page.count()).toBe(0);
      expect(motion.count()).toBe(0);
      expect(stage.character).toBeNull();
    }
    expect(observers).toEqual(Array(3).fill({ observed: 1, disconnected: 1 }));
    expect(renderers.every((renderer) => renderer.disposed && renderer.forcedLoss && renderer.loop === null)).toBe(true);
    expect(kitDispose).not.toHaveBeenCalled();
    expect(released).not.toHaveBeenCalled();
    kit.dispose();
  });

  it("stops drawing while the context is lost and draws again once it is restored", () => {
    const { canvas, events } = fakeCanvas();
    const onContextLoss = vi.fn();
    const stage = createStage("editor", canvas, { size: { width: 64, height: 64 }, onContextLoss });
    const [renderer] = renderers;
    stage.show("agent");
    expect(stage.contextLost).toBe(false);
    const preventDefault = vi.fn();
    events.dispatch("webglcontextlost", { preventDefault });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(onContextLoss).toHaveBeenLastCalledWith(true);
    expect(renderer.loop).toBeNull();
    expect(stage.contextLost).toBe(true);
    const lostDraws = renderer.draws;
    stage.render();
    stage.setExpression("happy");
    expect(renderer.draws).toBe(lostDraws);
    events.dispatch("webglcontextrestored");
    expect(onContextLoss).toHaveBeenLastCalledWith(false);
    expect(stage.contextLost).toBe(false);
    expect(renderer.draws).toBeGreaterThan(lostDraws);
    renderer.lost = true;
    expect(stage.contextLost).toBe(true);
    stage.dispose();
    expect(observers).toEqual([]);
  });

  it("draws the wooden base only when the caller keeps it", () => {
    const bases = (turntable?: boolean) => {
      const { canvas } = fakeCanvas();
      const stage = createStage("editor", canvas, { size: { width: 64, height: 64 }, turntable });
      const character = stage.show("agent");
      const count = character.root.parent!.children.filter((node) => node !== character.root).length;
      stage.dispose();
      return count;
    };
    expect(bases()).toBe(2);
    expect(bases(true)).toBe(2);
    expect(bases(false)).toBe(0);
  });

  it.each([
    ["editor", {}],
    ["avatar", { time: 0.5 }],
    ["login", { clock: () => 0 }],
    ["login", {}],
  ] as const)("fits the arms of a %s stage character to its hands", (preset, options) => {
    const { canvas } = fakeCanvas();
    const stage = createStage(preset, canvas, { size: { width: 64, height: 64 }, ...options });
    const character = stage.show("agent");
    const arms: T.Mesh[] = [];
    character.root.traverse((node) => {
      if (node instanceof T.Mesh && node.userData.character === "agent") arms.push(node);
    });
    expect(arms).toHaveLength(2);
    for (const arm of arms) {
      const points = arm.geometry.getAttribute("position");
      const at = (i: number) => new T.Vector3().fromBufferAttribute(points, i);
      let length = 0, prior = at(0);
      for (let row = 1; row < ARM_ROWS; row++) {
        const index = 1 + (row - 1) * ARM_SIDES;
        const center = at(index).lerp(at(index + ARM_SIDES / 2), 0.5);
        length += center.distanceTo(prior);
        prior = center;
      }
      length += at(points.count - 1).distanceTo(prior);
      expect(Math.abs(length - armSpan(at(points.count - 1).length()))).toBeLessThan(0.002);
      expect(length).toBeLessThan(ARM_LENGTH - 0.1);
    }
    stage.dispose();
  });

  it("draws the body shape of the appearance it is shown with", () => {
    const { canvas } = fakeCanvas();
    const stage = createStage("editor", canvas, { size: { width: 64, height: 64 } });
    const tall = { ...defaultAppearance("agent"), shape: "tall" } as const;
    const size = bodyDimensions("tall");
    const character = stage.show("agent", tall);
    expect(character.root.scale.toArray()).toEqual([size.widthScale, size.heightScale, size.widthScale]);
    stage.dispose();
  });

  it("draws the login stage only while the character moves or blinks", () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    let now = 1000;
    const clock = vi.spyOn(performance, "now").mockImplementation(() => now);
    try {
      const { canvas } = fakeCanvas();
      const stage = createStage("login", canvas);
      const [renderer] = renderers;
      expect(renderer.params.failIfMajorPerformanceCaveat).toBe(true);
      expect(renderer.ratio).toBe(1.5);
      const frames = (until: number) => {
        while (renderer.loop && now < until) {
          now += 1000 / 60;
          (renderer.loop as (time: number) => void)(now);
        }
      };
      stage.show("agent");
      frames(2000);
      expect(renderer.loop).toBeNull();
      const idle = renderer.draws;
      vi.advanceTimersByTime(3000);
      now += 3000;
      expect(renderer.loop).toBeNull();
      expect(renderer.draws).toBe(idle);
      now = 4100;
      vi.advanceTimersByTime(200);
      expect(renderer.loop).not.toBeNull();
      frames(4600);
      expect(renderer.loop).toBeNull();
      const blinked = renderer.draws;
      expect(blinked).toBeGreaterThan(idle);
      stage.character!.setEyesCovered(true);
      expect(renderer.loop).not.toBeNull();
      frames(6000);
      expect(renderer.loop).toBeNull();
      expect(renderer.draws - blinked).toBeGreaterThan(20);
      stage.dispose();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      clock.mockRestore();
      vi.useRealTimers();
    }
  });

  it("draws a login stage on a caller clock without a frame loop", () => {
    let time = 0;
    const { canvas } = fakeCanvas();
    const stage = createStage("login", canvas, { size: { width: 64, height: 64 }, clock: () => time });
    const [renderer] = renderers;
    const moldy = stage.show("agent");
    moldy.setEyesCovered(true);
    expect(renderer.loop).toBeNull();
    expect(moldy.busy()).toBe(true);
    for (; time < 1.6; time += 1 / 60) moldy.update(time);
    stage.render();
    expect(renderer.loop).toBeNull();
    expect(moldy.busy()).toBe(false);
    stage.dispose();
  });

  it("cancels the typing bounce when the page gets hidden", () => {
    const { canvas } = fakeCanvas();
    const stage = createStage("login", canvas);
    stage.show("agent");
    const cancel = vi.spyOn(stage.character!, "cancelTyping");
    page.dispatch("visibilitychange");
    expect(cancel).not.toHaveBeenCalled();
    (document as { hidden: boolean }).hidden = true;
    page.dispatch("visibilitychange");
    expect(cancel).toHaveBeenCalledTimes(1);
    stage.dispose();
  });

  it("asks for at most one frame loop for a burst of gaze input and stops three seconds after it ends", () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    let now = 1000;
    const clock = vi.spyOn(performance, "now").mockImplementation(() => now);
    try {
      const { canvas } = fakeCanvas();
      const stage = createStage("login", canvas);
      const [renderer] = renderers;
      const frames = (until: number) => {
        while (renderer.loop && now < until) {
          now += 1000 / 60;
          (renderer.loop as (time: number) => void)(now);
        }
      };
      stage.show("agent");
      frames(1500);
      expect(renderer.loop).toBeNull();
      const starts = renderer.starts;
      const wait = (ms: number) => {
        now += ms;
        vi.advanceTimersByTime(ms);
      };
      const heard = now;
      const before = renderer.draws;
      for (let i = 0; i < 30; i++) stage.character!.setGaze({ x: i / 30, y: 0, source: "pointer" });
      expect(renderer.starts).toBe(starts + 1);
      expect(renderer.draws).toBe(before);
      frames(heard + 1000);
      expect(renderer.loop).toBeNull();
      const looking = renderer.draws;
      wait(heard + 2900 - now);
      expect(renderer.loop).toBeNull();
      expect(renderer.draws).toBe(looking);
      wait(heard + 3000 - now);
      expect(renderer.loop).not.toBeNull();
      frames(heard + 4500);
      expect(renderer.loop).toBeNull();
      expect(stage.character!.busy(now / 1000)).toBe(false);
      expect(stage.character!.wakeAt()).toBeNull();
      stage.dispose();
    } finally {
      clock.mockRestore();
      vi.useRealTimers();
    }
  });
});

describe("avatar stage", () => {
  function frameOf(stage: ReturnType<typeof createStage>, renderer: FakeRenderer) {
    const camera = renderer.camera!;
    const character = stage.character!;
    character.root.updateMatrixWorld(true);
    camera.updateMatrixWorld(true);
    let top = -Infinity;
    const box = new T.Box3();
    const corner = new T.Vector3();
    character.root.traverseVisible((object) => {
      const mesh = object as T.Mesh;
      if (!mesh.isMesh) return;
      mesh.geometry.computeBoundingBox();
      box.copy(mesh.geometry.boundingBox!).applyMatrix4(mesh.matrixWorld);
      for (let i = 0; i < 8; i++) {
        corner.set(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z);
        top = Math.max(top, corner.project(camera).y);
      }
    });
    const mouth = character.mouthPoint(new T.Vector3()).project(camera).y;
    return { top, mouth };
  }

  it("draws on an opaque background with a 1024 shadow map and fits each look in the circle", () => {
    const { canvas } = fakeCanvas();
    const stage = createStage("avatar", canvas, { size: { width: 512, height: 512 }, time: 0.5 });
    const [renderer] = renderers;
    stage.setBackground("#f4ede3");
    expect(renderer.clear.at(-1)).toEqual(["#f4ede3", 1]);
    const looks = [
      defaultAppearance("a"),
      { ...defaultAppearance("a"), shape: "tall" as const, head: "party" as const },
      { ...defaultAppearance("a"), shape: "chubby" as const, head: "chef" as const },
    ];
    const tops: number[] = [];
    for (const look of looks) {
      stage.show("a", look);
      stage.render();
      const { top, mouth } = frameOf(stage, renderer);
      expect(top).toBeCloseTo(1 - AVATAR_FRAMING.topMargin, 3);
      expect(mouth).toBeCloseTo(AVATAR_FRAMING.mouthAboveCenter, 3);
      tops.push(renderer.camera!.top);
    }
    expect(new Set(tops).size).toBe(3);
    const mini = { ...defaultAppearance("a"), shape: "mini" as const, top: "none" as const };
    stage.show("a", mini);
    stage.render();
    expect(renderer.camera!.top).toBeGreaterThanOrEqual(AVATAR_FRAMING.minHalfHeight * (bodyDimensions("mini").heightScale / 1.32));
    const key = renderer.scene!.children.find((child) => (child as T.DirectionalLight).castShadow) as T.DirectionalLight;
    expect(key.shadow.mapSize.x).toBe(1024);
    stage.setBackground(null);
    expect(renderer.clear.at(-1)).toEqual([0, 0]);
    stage.dispose();
  });

  it("holds the hand item up in front of the body and lets go again", () => {
    const { canvas } = fakeCanvas();
    const stage = createStage("avatar", canvas, { size: { width: 64, height: 64 }, time: 0.5 });
    const moldy = stage.show("a", { ...defaultAppearance("a"), hand: "book" });
    const item = () => {
      moldy.root.updateMatrixWorld(true);
      const point = new T.Vector3();
      let found: T.Object3D | null = null;
      moldy.root.traverse((object) => {
        if (object.userData.item === "book") found = object;
      });
      return (found as T.Object3D | null)!.getWorldPosition(point);
    };
    const rest = item().clone();
    moldy.holdUp(true);
    const held = item().clone();
    const center = new T.Vector3(0, 0, 0);
    moldy.root.localToWorld(center);
    expect(Math.abs(held.x - center.x)).toBeLessThan(Math.abs(rest.x - center.x) * 0.6);
    expect(held.z).toBeGreaterThan(rest.z);
    moldy.update(1);
    expect(item().distanceTo(held)).toBeLessThan(0.01);
    moldy.holdUp(false);
    const off = item();
    expect(Math.abs(off.x - center.x)).toBeGreaterThan(Math.abs(held.x - center.x) * 1.5);
    expect(off.z).toBeLessThan(held.z);
    expect(HOLD_UP.hands[1][2]).toBeGreaterThan(0.55);
    stage.dispose();
  });

  it("draws a manual stage only when asked to", () => {
    const { canvas } = fakeCanvas();
    const stage = createStage("avatar", canvas, { size: { width: 64, height: 64 }, time: 0.5, manual: true, onDemand: true });
    const [renderer] = renderers;
    stage.setBackground("#f4ede3");
    stage.show("a", defaultAppearance("a"));
    stage.setExpression("happy");
    stage.setAppearance(defaultAppearance("a"));
    expect(renderer.draws).toBe(0);
    stage.render();
    expect(renderer.draws).toBe(1);
    stage.dispose();
  });
});

it.each(["editor", "avatar"] as const)("keeps the raised tulips clear of the smile in the %s camera", preset => {
  const stage = createStage(preset, fakeCanvas().canvas, { size: { width: 512, height: 512 }, time: 0.5, manual: true });
  try {
    for (const shape of ["normal", "tall", "chubby", "mini"] as const) {
      const actor = stage.show("smile", { ...defaultAppearance("smile"), shape, hand: "tulip-bouquet" });
      actor.holdUp(true);
      stage.setExpression("happy");
      stage.render();
      const camera = renderers[0].camera!;
      camera.updateMatrixWorld(true);
      actor.root.updateMatrixWorld(true);
      const hand = actor.root.getObjectByName("wardrobe-hand")!;
      const smile = new T.Box3();
      for (const y of [mouthHeight, mouthHeight - 0.07]) {
        const radius = radiusAt(y);
        for (const x of [-0.07, 0, 0.07]) {
          const lip = new T.Vector3(x, y, Math.sqrt(radius * radius - x * x));
          smile.expandByPoint(hand.parent!.localToWorld(lip).project(camera));
        }
      }
      smile.min.z = -1;
      const triangle = new T.Triangle();
      let count = 0;
      let covered = 0;
      hand.traverseVisible(node => {
        if (!(node instanceof T.Mesh)) return;
        const vertices = node.geometry.getAttribute("position");
        const index = node.geometry.index;
        const matrix = camera.projectionMatrix.clone().multiply(camera.matrixWorldInverse).multiply(node.matrixWorld);
        for (let i = 0; i < (index?.count ?? vertices.count); i += 3) {
          triangle.a.fromBufferAttribute(vertices, index?.getX(i) ?? i).applyMatrix4(matrix);
          triangle.b.fromBufferAttribute(vertices, index?.getX(i + 1) ?? i + 1).applyMatrix4(matrix);
          triangle.c.fromBufferAttribute(vertices, index?.getX(i + 2) ?? i + 2).applyMatrix4(matrix);
          count++;
          if (smile.intersectsTriangle(triangle)) covered++;
        }
      });
      expect(count).toBeGreaterThan(0);
      expect.soft(covered, shape).toBe(0);
    }
  } finally {
    stage.dispose();
  }
});
