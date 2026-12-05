import { windowLandscape } from "./interior";
import * as T from "three";

/** The same glazing on both greenhouse roof panels and in the aquarium. */
export function roomFinishes(dispatcherLabel: string) {
  const landscape = windowLandscape();
  const dayPane = new T.MeshBasicMaterial({ map: landscape });
  const glass = new T.MeshStandardMaterial({
    color: "#acdbcd",
    transparent: true,
    opacity: 0.24,
    roughness: 0.23,
    depthWrite: false,
  });
  const canvas = document.createElement("canvas");
  canvas.width = 480;
  canvas.height = 112;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "#364e49";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "#dfbb80";
  ctx.lineWidth = 4;
  ctx.strokeRect(5, 5, 470, 102);
  ctx.fillStyle = "#fff2ca";
  ctx.font = "600 55px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(dispatcherLabel, 240, 57, 442);
  const label = new T.CanvasTexture(canvas);
  label.colorSpace = T.SRGBColorSpace;
  const geometry = new T.PlaneGeometry(1.7, 0.39);
  const paint = new T.MeshStandardMaterial({ map: label, roughness: 0.85 });
  const placard = new T.Mesh(geometry, paint);
  return {
    glass,
    dayPane,
    placard,
    dispose() {
      glass.dispose();
      landscape.dispose();
      dayPane.dispose();
      geometry.dispose();
      paint.dispose();
      label.dispose();
    },
  };
}
