import { expect, it } from "vitest";
import { collectGpuTimes, type RenderTiming } from "./render-timing";

function fakeTimer() {
  const ready = new Map<WebGLQuery, number>();
  const deleted: WebGLQuery[] = [];
  const state = { disjoint: false };
  const ext = { TIME_ELAPSED_EXT: 1, GPU_DISJOINT_EXT: 2 };
  const gl = {
    QUERY_RESULT_AVAILABLE: 3,
    QUERY_RESULT: 4,
    getParameter(name: number) {
      if (name !== ext.GPU_DISJOINT_EXT) throw Error("unexpected parameter");
      const value = state.disjoint;
      state.disjoint = false;
      return value;
    },
    getQueryParameter(query: WebGLQuery, name: number) {
      return name === 3 ? ready.has(query) : ready.get(query);
    },
    deleteQuery(query: WebGLQuery) {
      deleted.push(query);
    },
  } as unknown as WebGL2RenderingContext;
  const timing: RenderTiming = { recording: true, cpu: [], gpu: [], gpuDropped: 0, pending: [], timer: { gl, ext } };
  return { timing, ready, deleted, state };
}

it("reads finished GPU queries in order and waits for the rest", () => {
  const { timing, ready, deleted } = fakeTimer();
  const [a, b, c] = [{}, {}, {}] as WebGLQuery[];
  timing.pending.push(a, b, c);
  ready.set(a, 2_000_000);
  ready.set(c, 5_000_000);
  collectGpuTimes(timing);
  expect(timing.gpu).toEqual([2]);
  expect(timing.pending).toEqual([b, c]);
  ready.set(b, 3_000_000);
  collectGpuTimes(timing);
  expect(timing.gpu).toEqual([2, 3, 5]);
  expect(deleted).toEqual([a, b, c]);
});

it("drops every pending query when the GPU reports a disjoint period, even before results arrive", () => {
  const { timing, ready, deleted, state } = fakeTimer();
  const [a, b] = [{}, {}] as WebGLQuery[];
  timing.pending.push(a, b);
  state.disjoint = true;
  collectGpuTimes(timing);
  ready.set(a, 2_000_000);
  ready.set(b, 3_000_000);
  collectGpuTimes(timing);
  expect(timing.gpu).toEqual([]);
  expect(timing.gpuDropped).toBe(2);
  expect(timing.pending).toEqual([]);
  expect(deleted).toEqual([a, b]);
});

it("does nothing without a recording or a timer extension", () => {
  expect(() => collectGpuTimes(undefined)).not.toThrow();
  const timing: RenderTiming = { recording: true, cpu: [], gpu: [], gpuDropped: 0, pending: [] };
  collectGpuTimes(timing);
  expect(timing).toEqual({ recording: true, cpu: [], gpu: [], gpuDropped: 0, pending: [] });
});
