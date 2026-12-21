import { staff, studioShapes } from "./view";
import { afterEach, expect, it, vi } from "vitest";
import {
  MEASURE_PROPS,
  gpuRenderSummary,
  measureScene,
  summarizeRenderTimes,
  type MeasureMode,
} from "./measure";

const mountOffice = vi.hoisted(() => vi.fn());
vi.mock("./view", () => ({
  mountOffice,
  staff: ["studio-guide", "studio-2", "studio-3", "studio-4", "studio-5", "studio-6"],
  studioShapes: ["normal", "mini", "normal", "chubby", "tall", "normal"],
}));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function startMeasurement(
  contextsIntact: boolean,
  mode: MeasureMode = "mesh",
  gpu: (cpu: number[]) => number[] = (cpu) => cpu.map((value) => value / 2),
) {
  let tick = 0;
  let recording = false;
  const cpu: number[] = [];
  const scene = {
    get renderedFrames() {
      return Math.floor(tick / 2);
    },
    startRenderTiming: vi.fn(() => {
      recording = true;
    }),
    stopRenderTiming: vi.fn(() => {
      recording = false;
    }),
    renderTimes: () => ({
      cpu,
      gpu: gpu(cpu),
      gpuSupported: true,
      gpuDropped: 0,
      gpuPending: 0,
    }),
    setEmployeeYoung: vi.fn(),
    setEmployeeAppearance: vi.fn(),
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
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    tick += 1;
    if (recording && tick % 2 === 0) cpu.push(cpu.length % 2 ? 4 : 2);
    callback(tick * 10);
  });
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
    mode,
    new AbortController().signal,
    "디스패처",
  );
  return { result, scene, cpu };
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

it("rejects a scene whose WebGL context was lost even when frames still arrive", async () => {
  const { result, scene } = startMeasurement(false);
  await expect(result).rejects.toThrow("Incomplete rendered scene");
  expect(scene.dispose).toHaveBeenCalledOnce();
});

it("reports the median and 95th percentile of CPU and GPU render time inside the window", async () => {
  const { result, scene, cpu } = startMeasurement(true);
  const measured = await result;
  expect(scene.startRenderTiming).toHaveBeenCalledOnce();
  expect(scene.stopRenderTiming).toHaveBeenCalledOnce();
  expect(measured.renderedFrames).toBe(cpu.length);
  expect(Math.abs(measured.renderedFrames - measured.frameCount)).toBeLessThanOrEqual(1);
  expect(measured.cpuRenderMs).toEqual(summarizeRenderTimes(cpu));
  expect(measured.cpuRenderMs?.p95).toBe(4);
  expect(measured.gpuRenderMs).toEqual(summarizeRenderTimes(cpu.map((value) => value / 2)));
  expect(measured.gpuSampleRatio).toBe(1);
});

it("withholds GPU render time when fewer than 90 percent of frames have a valid timer result", async () => {
  const { result } = startMeasurement(true, "mesh", (cpu) => cpu.slice(0, Math.floor(cpu.length * 0.8)));
  const measured = await result;
  expect(measured.gpuRenderMs).toBeNull();
  expect(measured.gpuSampleRatio).toBeLessThan(0.9);
  expect(measured.cpuRenderMs).not.toBeNull();
});

it.each([
  ["props", MEASURE_PROPS],
  ["young", MEASURE_PROPS],
  ["props-office", { top: "flower", head: "crown", face: "glasses", neck: "bell", hand: "pea-pod-cushion" }],
] as const)("dresses each of the six staff members with their own shape in %s", async (mode, props) => {
  const { result, scene } = startMeasurement(true, mode);
  await expect(result).resolves.toMatchObject({ mode });
  expect(scene.setEmployeeAppearance).toHaveBeenCalledTimes(6);
  expect(scene.setEmployeeYoung.mock.calls).toEqual(mode === "young" ? staff.map((id) => [id, true]) : []);
  staff.forEach((id, index) => {
    expect(scene.setEmployeeAppearance).toHaveBeenCalledWith(
      id,
      expect.objectContaining({ ...props, shape: studioShapes[index] }),
    );
  });
});

it("summarizes render times and rejects GPU results from devices without the timer", () => {
  expect(summarizeRenderTimes([])).toBeNull();
  expect(summarizeRenderTimes([4, 1, 3, 2])).toEqual({ median: 2.5, p95: 4 });
  expect(gpuRenderSummary({ gpu: [1, 2], gpuSupported: false }, 2).gpuRenderMs).toBeNull();
  expect(gpuRenderSummary({ gpu: [1, 2], gpuSupported: true }, 2).gpuRenderMs).toEqual({
    median: 1.5,
    p95: 2,
  });
});

it("keeps GPU render time from exactly 90 percent of frames and withholds it just below", () => {
  const gpu = Array.from({ length: 900 }, (_, i) => 1 + i / 1000);
  expect(gpuRenderSummary({ gpu, gpuSupported: true }, 1000).gpuRenderMs).not.toBeNull();
  expect(gpuRenderSummary({ gpu: gpu.slice(1), gpuSupported: true }, 1000).gpuRenderMs).toBeNull();
});
