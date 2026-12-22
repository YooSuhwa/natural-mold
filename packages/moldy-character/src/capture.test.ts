import { afterEach, expect, it, vi } from "vitest";
import { defaultAppearance } from "./appearance";
import { EMPLOYEE_TINTS, TINT_PRESETS } from "./catalog.generated";
import {
  AVATAR_BACKGROUND_CONTRAST,
  AVATAR_BACKGROUNDS,
  CAPTURE_KEEP_MS,
  CAPTURE_MIN_COVERAGE,
  CAPTURE_TIMEOUT_MS,
  CaptureError,
  avatarBackground,
  capture,
  colorDistance,
  releaseCaptureStage,
} from "./capture";

const createStage = vi.hoisted(() => vi.fn());
vi.mock("./stage/presets", () => ({ createStage }));

afterEach(() => {
  releaseCaptureStage();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

interface FakeOptions {
  failOn?: string;
  loseOn?: string;
  encodeLoss?: "restore" | "lose";
  covered?: number;
  alpha?: number;
  hang?: boolean;
  slow?: number;
}

function fakeStage({ failOn, loseOn, encodeLoss, covered = 0.5, alpha, hang, slow }: FakeOptions = {}) {
  const drawn: string[] = [];
  let current = "";
  let background: string | null = null;
  const canvas = {
    width: 10,
    height: 10,
    toBlob(callback: (blob: Blob | null) => void, type: string) {
      if (hang) return;
      if (encodeLoss === "restore") stage.contextLost = false;
      if (encodeLoss === "lose" && current === loseOn) stage.contextLost = true;
      const blob = current === failOn ? null : new Blob([current], { type });
      if (slow) {
        setTimeout(() => callback(blob), slow);
        return;
      }
      callback(current === failOn ? null : new Blob([current], { type }));
    },
    getContext: () => ({
      drawImage: () => {},
      getImageData: (_x: number, _y: number, width: number, height: number) => {
        const color = Number.parseInt((background ?? "#000000").slice(1), 16);
        const data = new Uint8ClampedArray(width * height * 4);
        const count = Math.round(covered * width * height);
        for (let i = 0; i < width * height; i++) {
          const differs = i < count;
          data[i * 4] = differs ? ((color >> 16) & 255) ^ 0x40 : (color >> 16) & 255;
          data[i * 4 + 1] = (color >> 8) & 255;
          data[i * 4 + 2] = color & 255;
          data[i * 4 + 3] = alpha ?? (background || differs ? 255 : 0);
        }
        return { data };
      },
    }),
  };
  vi.stubGlobal("document", { createElement: () => canvas });
  const moldy = { holdUp: vi.fn() };
  const stage = {
    show: vi.fn((id: string) => {
      current = id;
      return moldy;
    }),
    setBackground: vi.fn((color: string | null) => {
      background = color;
    }),
    setExpression: vi.fn((expression: string) => {
      current += ":" + expression;
    }),
    render: vi.fn(() => {
      drawn.push(current);
      if (current === loseOn && encodeLoss !== "lose") stage.contextLost = true;
    }),
    dispose: vi.fn(),
    contextLost: false,
  };
  createStage.mockReturnValue(stage);
  return { stage, canvas, drawn, moldy };
}

const reason = (promise: Promise<unknown>) =>
  promise.then(
    () => "resolved",
    (error) => (error instanceof CaptureError ? error.reason : String(error)),
  );

it("captures every item with the avatar spec on one hidden canvas", async () => {
  const { stage, canvas, drawn, moldy } = fakeStage();
  const a = { ...defaultAppearance("a"), shape: "tall" as const, tint: "#ffffff" };
  const b = defaultAppearance("b");
  const images = await capture([
    { id: "a", appearance: a },
    { id: "b", appearance: b, expression: "happy" },
  ]);
  expect(stage.show).toHaveBeenNthCalledWith(1, "a", a);
  expect(stage.show).toHaveBeenNthCalledWith(2, "b", b);
  expect(moldy.holdUp).toHaveBeenCalledTimes(2);
  expect(moldy.holdUp).toHaveBeenCalledWith(true);
  expect(stage.setBackground.mock.calls).toEqual([[avatarBackground(a.tint)], [avatarBackground(b.tint)]]);
  expect(stage.setBackground.mock.calls[0][0]).not.toBe(stage.setBackground.mock.calls[1][0]);
  expect(createStage).toHaveBeenCalledOnce();
  expect(createStage).toHaveBeenCalledWith("avatar", canvas, expect.objectContaining({
    maxDpr: 1,
    onDemand: true,
    manual: true,
    size: { width: 512, height: 512 },
    time: 0.5,
  }));
  expect(drawn).toEqual(["a:neutral", "b:happy"]);
  expect(await Promise.all(images.map((image) => image.text()))).toEqual(["a:neutral", "b:happy"]);
  expect(images.map((image) => image.type)).toEqual(["image/png", "image/png"]);
  expect(stage.render).toHaveBeenCalledTimes(2);
  expect(stage.dispose).not.toHaveBeenCalled();
});

it("keeps one stage for later captures and releases it after a quiet period", async () => {
  vi.useFakeTimers();
  const { stage } = fakeStage();
  await capture([{ id: "a", appearance: defaultAppearance("a") }]);
  await vi.advanceTimersByTimeAsync(CAPTURE_KEEP_MS - 1);
  await capture([{ id: "b", appearance: defaultAppearance("b") }]);
  expect(createStage).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(CAPTURE_KEEP_MS - 1);
  expect(stage.dispose).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(stage.dispose).toHaveBeenCalledOnce();
  await capture([{ id: "c", appearance: defaultAppearance("c") }]);
  expect(createStage).toHaveBeenCalledTimes(2);
});

it("makes a new stage for a different preset or a lost context", async () => {
  const { stage } = fakeStage();
  await capture([{ id: "a", appearance: defaultAppearance("a") }]);
  await capture([{ id: "a", appearance: defaultAppearance("a") }], { preset: "editor", size: 256 });
  expect(stage.dispose).toHaveBeenCalledOnce();
  expect(createStage).toHaveBeenCalledTimes(2);
  stage.contextLost = true;
  stage.render.mockImplementation(() => {});
  const next = fakeStage().stage;
  await capture([{ id: "a", appearance: defaultAppearance("a") }], { preset: "editor", size: 256 });
  expect(createStage).toHaveBeenCalledTimes(3);
  expect(next.dispose).not.toHaveBeenCalled();
});

it("does not keep a stage built on a borrowed kit", async () => {
  const { stage } = fakeStage();
  await capture([{ id: "a", appearance: defaultAppearance("a") }], { kit: {} as never });
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it("runs overlapping captures one after another on the shared stage", async () => {
  const { drawn } = fakeStage();
  const [first, second] = await Promise.all([
    capture([{ id: "a", appearance: defaultAppearance("a") }, { id: "b", appearance: defaultAppearance("b") }]),
    capture([{ id: "c", appearance: defaultAppearance("c") }]),
  ]);
  expect(drawn).toEqual(["a:neutral", "b:neutral", "c:neutral"]);
  expect(await Promise.all([...first, ...second].map((image) => image.text()))).toEqual([
    "a:neutral",
    "b:neutral",
    "c:neutral",
  ]);
});

it("keeps the editor capture transparent and without the hold-up pose", async () => {
  const { stage, moldy } = fakeStage({ covered: 0 });
  await capture([{ id: "a", appearance: defaultAppearance("a") }], { preset: "editor", size: 256 });
  expect(stage.setBackground).toHaveBeenCalledWith(null);
  expect(moldy.holdUp).toHaveBeenCalledWith(false);
  expect(moldy.holdUp).not.toHaveBeenCalledWith(true);
});

it("fails when an image cannot be encoded and releases the stage", async () => {
  const { stage } = fakeStage({ failOn: "b:neutral" });
  const result = capture([
    { id: "a", appearance: defaultAppearance("a") },
    { id: "b", appearance: defaultAppearance("b") },
  ]);
  expect(await reason(result)).toBe("encode");
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it.each([
  ["lost while drawing", undefined],
  ["lost while drawing and restored before encoding", "restore"],
  ["lost only while encoding", "lose"],
] as const)("fails instead of returning a blank image when the context is %s", async (_, encodeLoss) => {
  const { stage } = fakeStage({ loseOn: "a:neutral", encodeLoss });
  expect(await reason(capture([{ id: "a", appearance: defaultAppearance("a") }]))).toBe("context-lost");
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it("fails when too few pixels differ from the background", async () => {
  fakeStage({ covered: CAPTURE_MIN_COVERAGE - 0.02 });
  expect(await reason(capture([{ id: "a", appearance: defaultAppearance("a") }]))).toBe("empty");
  fakeStage({ covered: CAPTURE_MIN_COVERAGE + 0.02 });
  expect(await reason(capture([{ id: "a", appearance: defaultAppearance("a") }]))).toBe("resolved");
});

it.each([0, 254])("fails when the drawn buffer is not opaque behind a background (alpha %i)", async (alpha) => {
  fakeStage({ covered: 1, alpha });
  expect(await reason(capture([{ id: "a", appearance: defaultAppearance("a") }]))).toBe("empty");
});

it("still counts see-through pixels when the capture has no background", async () => {
  fakeStage({ covered: 0.5 });
  const transparent = capture([{ id: "a", appearance: defaultAppearance("a") }], { background: null, minCoverage: 0.4 });
  expect(await reason(transparent)).toBe("resolved");
});

it("gives up when one image takes longer than ten seconds and releases the stage", async () => {
  vi.useFakeTimers();
  const { stage } = fakeStage({ hang: true });
  const result = reason(capture([{ id: "a", appearance: defaultAppearance("a") }]));
  let settled = false;
  void result.then(() => (settled = true));
  await vi.advanceTimersByTimeAsync(CAPTURE_TIMEOUT_MS - 1);
  expect(settled).toBe(false);
  await vi.advanceTimersByTimeAsync(1);
  expect(await result).toBe("timeout");
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it("keeps the cream background for every preset and agent color and switches for pale colors", () => {
  for (const tint of [...TINT_PRESETS, ...EMPLOYEE_TINTS]) expect(avatarBackground(tint)).toBe(AVATAR_BACKGROUNDS[0]);
  expect(colorDistance("#ffffff", AVATAR_BACKGROUNDS[0])).toBeLessThan(AVATAR_BACKGROUND_CONTRAST);
  expect(avatarBackground("#ffffff")).toBe("#3f4b5c");
  expect(avatarBackground("#f4ede3")).toBe("#3f4b5c");
  for (const tint of ["#000000", "#f6e8ee", "#7a8fa6", "#3f4b5c"]) {
    expect(colorDistance(tint, avatarBackground(tint))).toBeGreaterThanOrEqual(AVATAR_BACKGROUND_CONTRAST);
  }
  expect(avatarBackground("#3f4b5c")).toBe(AVATAR_BACKGROUNDS[0]);
});

it("allows a batch longer than ten seconds when every image finishes in time", async () => {
  vi.useFakeTimers();
  fakeStage({ slow: CAPTURE_TIMEOUT_MS - 1000 });
  const result = reason(
    capture([
      { id: "a", appearance: defaultAppearance("a") },
      { id: "b", appearance: defaultAppearance("b") },
    ]),
  );
  await vi.advanceTimersByTimeAsync(2 * CAPTURE_TIMEOUT_MS);
  expect(await result).toBe("resolved");
});
