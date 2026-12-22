import * as T from "three";
import type { Appearance } from "../appearance";
import { avatarBackground } from "../capture";
import { createEmployee } from "../character/model";
import { MoldyKit } from "../kit";
import { aimAvatarCamera } from "./avatar-camera";
import type { DressUpView } from "./dress-up";
import { createRenderer, fitShape, lightScene, stageEnvironment } from "./scene";

export const THUMBNAIL_SIZE = 192;

export interface ThumbnailShot {
  part: DressUpView | "tint";
  id: string;
  tint: string;
  alone?: boolean;
}

export interface ThumbnailRig {
  readonly lost: boolean;
  shoot(shot: ThumbnailShot): Promise<Blob | null>;
  portrait(look: Appearance): Promise<Blob | null>;
  dispose(): void;
}

type Point = readonly [number, number, number];

interface CloseUp {
  at: Point;
  from: Point;
  half: number;
}

const CLOSE_UPS: Partial<Record<ThumbnailShot["part"], CloseUp>> = {
  tint: { at: [0, 0.86, 0], from: [0.3, 1.3, 4.2], half: 0.84 },
  shape: { at: [0, 0.74, 0], from: [0.4, 1.4, 4.2], half: 1 },
  top: { at: [0, 1.6, 0], from: [0.3, 2.2, 4.2], half: 0.46 },
  head: { at: [0, 1.4, 0], from: [0.6, 2.1, 4.2], half: 0.76 },
  face: { at: [0, 0.86, 0.3], from: [0.25, 1.2, 4.2], half: 0.6 },
  neck: { at: [0, 0.5, 0.3], from: [0.25, 1.1, 4.2], half: 0.62 },
};
const ITEM_MARGIN = 1.2;
const POSE_TIME = 0.5;

function bareLook(tint: string): Appearance {
  return { tint, shape: "normal", top: "none", head: "none", face: "none", neck: "none", hand: "none" };
}

export function createThumbnailRig(): ThumbnailRig {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = THUMBNAIL_SIZE;
  const renderer = createRenderer(canvas, { dpr: 1 });
  renderer.setSize(THUMBNAIL_SIZE, THUMBNAIL_SIZE, false);
  const kit = new MoldyKit();
  const environment = stageEnvironment();
  const scene = new T.Scene();
  const key = lightScene(scene, environment, { size: 512, radius: 8, blurSamples: 12 });
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 20);
  const character = createEmployee(kit, kit.group(scene), "thumbnail", bareLook("#ffffff"));
  const body = character.attach("head-decoration");
  const flesh = body.children.filter((part) => !part.name.startsWith("wardrobe-"));
  const wrist = character.attach("right-wrist");
  const paw = flesh.find((part) => part.getObjectById(wrist.id))!;
  let lost = false;
  let disposed = false;
  function onLost(event: Event) {
    event.preventDefault();
    lost = true;
  }
  canvas.addEventListener("webglcontextlost", onLost);

  const box = new T.Box3();
  const corner = new T.Vector3();
  const middle = new T.Vector3();
  function frameItem(subject: T.Object3D) {
    subject.updateWorldMatrix(true, true);
    box.setFromObject(subject, true).getCenter(middle);
    camera.position.set(middle.x + 0.35, middle.y + 0.8, middle.z + 4);
    camera.lookAt(middle);
    camera.updateMatrixWorld();
    let [left, right, bottom, top] = [Infinity, -Infinity, Infinity, -Infinity];
    for (let i = 0; i < 8; i++) {
      corner.set(
        i & 1 ? box.max.x : box.min.x,
        i & 2 ? box.max.y : box.min.y,
        i & 4 ? box.max.z : box.min.z,
      );
      corner.applyMatrix4(camera.matrixWorldInverse);
      left = Math.min(left, corner.x);
      right = Math.max(right, corner.x);
      bottom = Math.min(bottom, corner.y);
      top = Math.max(top, corner.y);
    }
    const half = (Math.max(right - left, top - bottom) / 2) * ITEM_MARGIN;
    const [x, y] = [(left + right) / 2, (top + bottom) / 2];
    Object.assign(camera, { left: x - half, right: x + half, bottom: y - half, top: y + half });
  }
  function frameBody({ at, from, half }: CloseUp) {
    camera.position.set(...from);
    camera.lookAt(...at);
    Object.assign(camera, { left: -half, right: half, bottom: -half, top: half });
  }

  function pose(look: Appearance, holding: boolean) {
    fitShape(character, look);
    character.setAppearance(look);
    character.holdUp(holding);
    character.update(POSE_TIME);
  }
  function develop() {
    renderer.render(scene, camera);
    return new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/webp", 0.92));
  }

  return {
    get lost() {
      return lost || renderer.getContext().isContextLost();
    },
    shoot({ part, id, tint, alone = false }) {
      pose({ ...bareLook(tint), [part]: id }, part === "hand");
      const closeUp = alone ? undefined : CLOSE_UPS[part];
      const subject = id === "none" ? paw : body.getObjectByName("wardrobe-" + part)!;
      for (const piece of flesh) piece.visible = Boolean(closeUp) || piece === subject;
      if (closeUp) frameBody(closeUp);
      else frameItem(subject);
      camera.updateProjectionMatrix();
      renderer.setClearColor(0x000000, 0);
      return develop();
    },
    portrait(look) {
      pose(look, true);
      for (const piece of flesh) piece.visible = true;
      aimAvatarCamera(character, camera);
      renderer.setClearColor(avatarBackground(look.tint), 1);
      return develop();
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      canvas.removeEventListener("webglcontextlost", onLost);
      character.dispose();
      kit.dispose();
      key.shadow.dispose();
      environment.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
