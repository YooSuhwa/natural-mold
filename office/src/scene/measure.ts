import { mountOffice } from "./view";

export async function measureScene(
  canvas: HTMLCanvasElement,
  mode: "mesh" | "portrait",
  signal: AbortSignal,
  dispatcherLabel: string,
) {
  const portrait =
    mode === "portrait"
      ? (await import("../characters/portrait/actor")).createPortrait
      : undefined;
  signal.throwIfAborted();
  const scene = mountOffice(canvas, () => {}, portrait, false, dispatcherLabel);
  let interrupted = document.hidden;
  function interrupt() {
    interrupted = true;
  }
  document.addEventListener("visibilitychange", interrupt);
  window.addEventListener("resize", interrupt);
  const frame = () =>
    new Promise<number>((resolve) => requestAnimationFrame(resolve));
  try {
    const start = await frame();
    let previous = start;
    while (previous - start < 1000) {
      signal.throwIfAborted();
      previous = await frame();
    }
    const begin = previous;
    const intervals: number[] = [];
    while (previous - begin < 4500) {
      signal.throwIfAborted();
      const now = await frame();
      intervals.push(now - previous);
      previous = now;
    }
    if (interrupted) throw new Error("Scene measurement interrupted");
    const gl = canvas.getContext("webgl2");
    if (!gl || gl.isContextLost()) throw new Error("WebGL context lost");
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    intervals.sort((a, b) => a - b);
    const { memory, frames, staffCount } = scene.diagnostics();
    if (frames < 2 || memory.geometries === 0)
      throw new Error("No rendered scene");
    return {
      mode,
      gpu: info
        ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL)
        : gl.getParameter(gl.RENDERER),
      browser: navigator.userAgent,
      pixels: [canvas.width, canvas.height],
      staffCount,
      frameCount: intervals.length,
      elapsedMs: Math.round(previous - begin),
      fps: Number(((1000 * intervals.length) / (previous - begin)).toFixed(1)),
      p95Ms: Number(
        intervals[Math.ceil(intervals.length * 0.95) - 1].toFixed(1),
      ),
      memory,
    };
  } finally {
    document.removeEventListener("visibilitychange", interrupt);
    window.removeEventListener("resize", interrupt);
    scene.dispose();
  }
}
