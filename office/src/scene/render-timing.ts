export interface TimerQueryExtension {
  TIME_ELAPSED_EXT: number;
  GPU_DISJOINT_EXT: number;
}

export interface RenderTiming {
  recording: boolean;
  cpu: number[];
  gpu: number[];
  gpuDropped: number;
  pending: WebGLQuery[];
  timer?: { gl: WebGL2RenderingContext; ext: TimerQueryExtension };
}

export function collectGpuTimes(timing: RenderTiming | undefined) {
  const timer = timing?.timer;
  if (!timing || !timer) return;
  if (timer.gl.getParameter(timer.ext.GPU_DISJOINT_EXT)) {
    timing.gpuDropped += timing.pending.length;
    for (const query of timing.pending.splice(0)) timer.gl.deleteQuery(query);
    return;
  }
  while (timing.pending.length) {
    const query = timing.pending[0];
    if (!timer.gl.getQueryParameter(query, timer.gl.QUERY_RESULT_AVAILABLE)) break;
    timing.pending.shift();
    timing.gpu.push(timer.gl.getQueryParameter(query, timer.gl.QUERY_RESULT) / 1e6);
    timer.gl.deleteQuery(query);
  }
}
