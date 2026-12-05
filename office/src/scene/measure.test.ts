import { afterEach, expect, it, vi } from "vitest";
import { measureScene } from "./measure";

const mountOffice = vi.hoisted(() => vi.fn());
vi.mock("./view", () => ({ mountOffice }));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function startMeasurement(contextsIntact: boolean) {
  let tick = 0;
  const scene = {
    get renderedFrames() {
      return Math.floor(tick / 2);
    },
    diagnostics: () => ({
      contextsIntact,
      staffCount: 6,
      memory: { geometries: 100, textures: 10 },
    }),
    dispose: vi.fn(),
  };
  mountOffice.mockReturnValue(scene);
  vi.stubGlobal("document", new EventTarget());
  vi.stubGlobal("window", new EventTarget());
  vi.stubGlobal("navigator", { userAgent: "test" });
  // One completed render for every two 10 ms browser callbacks.
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
    callback(++tick * 10),
  );
  const gl = {
    isContextLost: () => false,
    getExtension: () => null,
    getParameter: () => "test",
  };
  const canvas = Object.assign(new EventTarget(), {
    width: 800,
    height: 600,
    getContext: () => gl,
  });
  const result = measureScene(
    canvas as unknown as HTMLCanvasElement,
    "mesh",
    new AbortController().signal,
    "디스패처",
  );
  return { result, scene };
}

it("counts completed scene renders when browser callbacks run more often", async () => {
  const { result, scene } = startMeasurement(true);
  await expect(result).resolves.toMatchObject({
    frameCount: 225,
    elapsedMs: 4500,
    fps: 50,
    p95Ms: 20,
  });
  expect(scene.dispose).toHaveBeenCalledOnce();
});

it("rejects an incomplete cast even when the room renderer still produces frames", async () => {
  const { result, scene } = startMeasurement(false);
  await expect(result).rejects.toThrow("Incomplete rendered scene");
  expect(scene.dispose).toHaveBeenCalledOnce();
});
