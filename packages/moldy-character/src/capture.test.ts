import { afterEach, expect, it, vi } from "vitest";
import { defaultAppearance } from "./appearance";
import { capture } from "./capture";

const createStage = vi.hoisted(() => vi.fn());
vi.mock("./stage/presets", () => ({ createStage }));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function fakeStage(failOn?: string, loseOn?: string, encodeLoss?: "restore" | "lose") {
  const drawn: string[] = [];
  let current = "";
  const canvas = {
    toBlob(callback: (blob: Blob | null) => void, type: string) {
      if (encodeLoss === "restore") stage.contextLost = false;
      if (encodeLoss === "lose" && current === loseOn) stage.contextLost = true;
      callback(current === failOn ? null : new Blob([current], { type }));
    },
  };
  vi.stubGlobal("document", { createElement: () => canvas });
  const stage: {
    show: (id: string, appearance?: unknown) => void;
    setAppearance: () => void;
    setExpression: (expression: string) => void;
    render: () => void;
    dispose: () => void;
    contextLost: boolean;
  } = {
    show: vi.fn((id: string) => {
      current = id;
    }),
    setAppearance: vi.fn(),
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
  return { stage, canvas, drawn };
}

it("renders every item in order on one hidden canvas and releases the stage", async () => {
  const { stage, canvas, drawn } = fakeStage();
  const a = { ...defaultAppearance("a"), shape: "tall" as const };
  const b = defaultAppearance("b");
  const images = await capture([
    { id: "a", appearance: a },
    { id: "b", appearance: b, expression: "happy" },
  ]);
  expect(stage.show).toHaveBeenNthCalledWith(1, "a", a);
  expect(stage.show).toHaveBeenNthCalledWith(2, "b", b);
  expect(stage.setAppearance).not.toHaveBeenCalled();
  expect(createStage).toHaveBeenCalledOnce();
  expect(createStage).toHaveBeenCalledWith("editor", canvas, expect.objectContaining({
    maxDpr: 1,
    onDemand: true,
    size: { width: 512, height: 512 },
    time: 0.5,
  }));
  expect(drawn).toEqual(["a:neutral", "b:happy"]);
  expect(await Promise.all(images.map((image) => image.text()))).toEqual(["a:neutral", "b:happy"]);
  expect(images.map((image) => image.type)).toEqual(["image/png", "image/png"]);
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it("releases the stage when an image cannot be encoded", async () => {
  const { stage } = fakeStage("b:neutral");
  await expect(
    capture([
      { id: "a", appearance: defaultAppearance("a") },
      { id: "b", appearance: defaultAppearance("b") },
    ]),
  ).rejects.toThrow("Character capture failed");
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it("rejects instead of returning a blank image when the graphics context is lost", async () => {
  const { stage } = fakeStage(undefined, "b:neutral");
  await expect(
    capture([
      { id: "a", appearance: defaultAppearance("a") },
      { id: "b", appearance: defaultAppearance("b") },
    ]),
  ).rejects.toThrow("Character capture lost the graphics context");
  expect(stage.dispose).toHaveBeenCalledOnce();
});

it.each([
  ["lost while drawing and restored before encoding", "restore"],
  ["lost only while encoding", "lose"],
] as const)("rejects when the context is %s", async (_, encodeLoss) => {
  const { stage } = fakeStage(undefined, "a:neutral", encodeLoss);
  await expect(capture([{ id: "a", appearance: defaultAppearance("a") }])).rejects.toThrow(
    "Character capture lost the graphics context",
  );
  expect(stage.dispose).toHaveBeenCalledOnce();
});
