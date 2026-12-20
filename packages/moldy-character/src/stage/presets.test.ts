import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultAppearance } from "../appearance";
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
    setClearColor() {}
    setPixelRatio(ratio: number) {
      this.ratio = ratio;
    }
    setSize() {}
    setAnimationLoop(loop: unknown) {
      if (loop && !this.loop) this.starts++;
      this.loop = loop;
    }
    render() {
      this.draws++;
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
