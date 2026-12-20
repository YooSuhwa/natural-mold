import type * as T from "three";
import type { Appearance, Expression } from "./appearance";
import type { MoldyKit } from "./kit";
import { createStage, type StagePreset } from "./stage/presets";

export interface CaptureItem {
  id: string;
  appearance: Appearance;
  expression?: Expression;
}

export interface CaptureSpec {
  preset?: StagePreset;
  size?: number;
  type?: string;
  time?: number;
  kit?: MoldyKit;
  environment?: T.Texture;
}

function encode(canvas: HTMLCanvasElement, type: string) {
  return new Promise<Blob>((resolve, reject) =>
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("Character capture failed"))),
      type,
    ),
  );
}

export async function capture(items: readonly CaptureItem[], spec: CaptureSpec = {}) {
  const size = spec.size ?? 512;
  const type = spec.type ?? "image/png";
  const canvas = document.createElement("canvas");
  const stage = createStage(spec.preset ?? "editor", canvas, {
    kit: spec.kit,
    environment: spec.environment,
    maxDpr: 1,
    onDemand: true,
    size: { width: size, height: size },
    time: spec.time ?? 0.5,
  });
  try {
    const images: Blob[] = [];
    for (const item of items) {
      stage.show(item.id, item.appearance);
      stage.setExpression(item.expression ?? "neutral");
      stage.render();
      if (stage.contextLost) throw new Error("Character capture lost the graphics context");
      const image = await encode(canvas, type);
      if (stage.contextLost) throw new Error("Character capture lost the graphics context");
      images.push(image);
    }
    return images;
  } finally {
    stage.dispose();
  }
}
