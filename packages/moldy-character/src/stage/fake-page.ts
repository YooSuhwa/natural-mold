import type * as T from "three";
import { vi } from "vitest";

export interface FakeRenderer {
  ratio: number;
  size: [number, number];
  lost: boolean;
  loop: (() => void) | null;
  draws: number;
  disposed: boolean;
  forcedLoss: boolean;
  clear: readonly [T.ColorRepresentation, number];
  scene: T.Scene | null;
  camera: T.OrthographicCamera | null;
}

export const renderers: FakeRenderer[] = [];

export function withFakeRenderer(three: typeof T) {
  class WebGLRenderer implements FakeRenderer {
    ratio = 1;
    size: [number, number] = [0, 0];
    lost = false;
    loop: (() => void) | null = null;
    draws = 0;
    disposed = false;
    forcedLoss = false;
    clear: readonly [T.ColorRepresentation, number] = ["#000000", 1];
    scene: T.Scene | null = null;
    camera: T.OrthographicCamera | null = null;
    shadowMap = { enabled: false, type: 0 };
    constructor() {
      renderers.push(this);
    }
    setClearColor(color: T.ColorRepresentation, alpha: number) {
      this.clear = [color, alpha];
    }
    setPixelRatio(ratio: number) {
      this.ratio = ratio;
    }
    setSize(width: number, height: number) {
      this.size = [width, height];
    }
    setAnimationLoop(loop: (() => void) | null) {
      this.loop = loop;
    }
    render(scene: T.Scene, camera: T.OrthographicCamera) {
      this.draws++;
      this.scene = scene;
      this.camera = camera;
      scene.updateMatrixWorld();
      camera.updateMatrixWorld();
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
  return { ...three, WebGLRenderer };
}

export class Listeners {
  private readonly active = new Map<string, Set<EventListener>>();
  addEventListener(type: string, listener: EventListener) {
    this.active.set(type, (this.active.get(type) ?? new Set()).add(listener));
  }
  removeEventListener(type: string, listener: EventListener) {
    this.active.get(type)?.delete(listener);
  }
  dispatch(type: string, event: object = {}) {
    for (const listener of [...(this.active.get(type) ?? [])]) listener(event as Event);
  }
  get count() {
    return [...this.active.values()].reduce((sum, listeners) => sum + listeners.size, 0);
  }
}

export class FakeCanvas extends Listeners {
  width = 0;
  height = 0;
  constructor(
    public box = { width: 0, height: 0 },
    private readonly context: object = {},
  ) {
    super();
  }
  getContext() {
    return this.context;
  }
  getBoundingClientRect() {
    return this.box;
  }
  toBlob(done: (blob: Blob | null) => void, type: string) {
    done(new Blob(["picture"], { type }));
  }
}

export function openPage(options: { reducedMotion?: boolean; ratio?: number } = {}) {
  renderers.length = 0;
  const motion = Object.assign(new Listeners(), { matches: options.reducedMotion ?? false });
  const resizers = new Set<() => void>();
  const canvases: FakeCanvas[] = [];
  const gradient = { addColorStop() {} };
  const context = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (target, key) => Reflect.get(target, key) ?? (() => undefined) },
  );
  let now = 1000;
  vi.spyOn(performance, "now").mockImplementation(() => now);
  vi.stubGlobal(
    "document",
    Object.assign(new Listeners(), {
      hidden: false,
      createElement: () => {
        const canvas = new FakeCanvas(undefined, context);
        canvases.push(canvas);
        return canvas;
      },
    }),
  );
  vi.stubGlobal("window", { devicePixelRatio: options.ratio ?? 2, matchMedia: () => motion });
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private readonly resized: () => void) {}
      observe() {
        resizers.add(this.resized);
      }
      disconnect() {
        resizers.delete(this.resized);
      }
    },
  );
  return {
    motion,
    resizers,
    canvases,
    run(seconds: number, frame = 1 / 60) {
      for (let left = seconds; left > 1e-6; left -= frame) {
        now += frame * 1000;
        for (const renderer of renderers) renderer.loop?.();
      }
    },
  };
}

export function closePage() {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
}
