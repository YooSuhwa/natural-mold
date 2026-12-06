/** Manual drawing interface used by the office portrait comparison. */
export default class Moldy {
  constructor(
    canvas: HTMLCanvasElement,
    options: {
      offscreen: true;
      follow: false;
      look: { tint: string; top: string; neck: string };
    },
  );
  gl: WebGL2RenderingContext | null;
  t0: number;
  externalCamera: boolean;
  rotation: number;
  orbitXZ: Float32Array;
  officeCamera: Float32Array;
  setExpr(name: string): void;
  _frame(now: number): void;
  destroy(): void;
}
