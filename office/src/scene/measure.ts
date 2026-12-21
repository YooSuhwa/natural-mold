import { defaultAppearance } from "@moldy/room-client/appearance";
import { mountOffice, staff, studioShapes } from "./view";

export type MeasureMode = "mesh" | "props" | "props-office" | "young" | "habits";

export const MEASURE_PROPS = {
  top: "top-sunflower",
  head: "polar-aviator",
  face: "swim-goggles",
  neck: "river-pearls",
  hand: "pea-pod-cushion",
} as const;

const OFFICE_PROPS = {
  top: "flower",
  head: "crown",
  face: "glasses",
  neck: "bell",
  hand: "pea-pod-cushion",
} as const;

const MIN_GPU_SAMPLE_RATIO = 0.9;

function percentile(sorted: readonly number[], fraction: number) {
  return sorted[Math.ceil(sorted.length * fraction) - 1];
}

export function summarizeRenderTimes(samples: readonly number[]) {
  if (!samples.length) return null;
  const sorted = [...samples].sort((a, b) => a - b);
  const middle = sorted.length / 2;
  const median = sorted.length % 2
    ? sorted[Math.floor(middle)]
    : (sorted[middle - 1] + sorted[middle]) / 2;
  return {
    median: Number(median.toFixed(3)),
    p95: Number(percentile(sorted, 0.95).toFixed(3)),
  };
}

export function gpuRenderSummary(
  times: { gpu: readonly number[]; gpuSupported: boolean },
  frames: number,
) {
  const ratio = frames ? times.gpu.length / frames : 0;
  return {
    gpuSampleRatio: Number(ratio.toFixed(3)),
    gpuRenderMs:
      times.gpuSupported && ratio >= MIN_GPU_SAMPLE_RATIO
        ? summarizeRenderTimes(times.gpu)
        : null,
  };
}

export async function measureScene(
  canvas: HTMLCanvasElement,
  mode: MeasureMode,
  signal: AbortSignal,
  dispatcherLabel: string,
) {
  signal.throwIfAborted();
  const scene = mountOffice(canvas, () => {}, dispatcherLabel);
  const habits = ["face", "head", "hand"] as const;
  const next = staff.map((_, index) => index % habits.length);
  const plays = staff.map(() => 0);
  function repeat() {
    if (mode !== "habits") return;
    staff.forEach((id, i) => {
      const kind = scene.playEmployeeHabit(id, habits[next[i]]);
      if (!kind) return;
      const step = i < habits.length ? 1 : -1;
      next[i] = (next[i] + step + habits.length) % habits.length;
      plays[i]++;
    });
  }
  if (mode !== "mesh")
    staff.forEach((id, index) =>
      scene.setEmployeeAppearance(id, {
        ...defaultAppearance(id),
        shape: studioShapes[index],
        ...(mode === "habits" ? { ...OFFICE_PROPS, hand: "mug" as const }
          : mode === "props-office" ? OFFICE_PROPS : MEASURE_PROPS),
      }),
    );
  if (mode === "young") staff.forEach((id) => scene.setEmployeeYoung(id, true));
  let interrupted = document.hidden;
  function interrupt() {
    interrupted = true;
  }
  canvas.addEventListener("webglcontextlost", interrupt);
  document.addEventListener("visibilitychange", interrupt);
  window.addEventListener("resize", interrupt);
  const frame = () =>
    new Promise<number>((resolve) => requestAnimationFrame(resolve));
  try {
    repeat();
    const start = await frame();
    let previous = start;
    while (previous - start < 1000) {
      signal.throwIfAborted();
      previous = await frame();
      repeat();
    }
    scene.startRenderTiming();
    const begin = previous;
    let end = begin;
    let rendered = scene.renderedFrames;
    const intervals: number[] = [];
    while (end - begin < 4500) {
      signal.throwIfAborted();
      end = await frame();
      repeat();
      if (interrupted) throw new Error("Scene measurement interrupted");
      if (scene.renderedFrames === rendered) continue;
      rendered = scene.renderedFrames;
      intervals.push(end - previous);
      previous = end;
    }
    scene.stopRenderTiming();
    if (mode === "habits" && plays.some((count) => count < 3))
      throw new Error("Incomplete gear habit measurement");
    for (let wait = 0; wait < 10 && scene.renderTimes().gpuPending; wait += 1)
      await frame();
    const times = scene.renderTimes();
    const { memory, contextsIntact, staffCount } = scene.diagnostics();
    if (!contextsIntact || !intervals.length || !memory.geometries)
      throw new Error("Incomplete rendered scene");
    const gl = canvas.getContext("webgl2");
    if (!gl || gl.isContextLost()) throw new Error("WebGL context lost");
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    intervals.sort((a, b) => a - b);
    return {
      mode,
      gpu: info
        ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL)
        : gl.getParameter(gl.RENDERER),
      browser: navigator.userAgent,
      pixels: [canvas.width, canvas.height],
      staffCount,
      frameCount: intervals.length,
      elapsedMs: Math.round(end - begin),
      fps: Number(((1000 * intervals.length) / (end - begin)).toFixed(1)),
      p95Ms: Number(percentile(intervals, 0.95).toFixed(1)),
      renderedFrames: times.cpu.length,
      cpuRenderMs: summarizeRenderTimes(times.cpu),
      ...gpuRenderSummary(times, times.cpu.length),
      gpuTimerSupported: times.gpuSupported,
      gpuDisjointFrames: times.gpuDropped,
      memory,
    };
  } finally {
    canvas.removeEventListener("webglcontextlost", interrupt);
    document.removeEventListener("visibilitychange", interrupt);
    window.removeEventListener("resize", interrupt);
    scene.dispose();
  }
}
