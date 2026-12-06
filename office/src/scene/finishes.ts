import { windowWeather, type Weather } from "./window-rain";
import type { Daypart } from "./daypart";
import type { OfficeSkin } from "./office-skin";
import { paintWindowPanorama } from "./window-panorama";
import * as T from "three";

/** Broad window reflections give metal, varnish and glass a shared light source. */
export function reflectedInterior() {
  const sky = document.createElement("canvas");
  sky.width = 512;
  sky.height = 256;
  const c = sky.getContext("2d")!;
  const room = c.createLinearGradient(0, 0, 0, 256);
  room.addColorStop(0, "#d0d5ce");
  room.addColorStop(0.44, "#ad9c86");
  room.addColorStop(0.53, "#80654f");
  room.addColorStop(1, "#624936");
  c.fillStyle = room;
  c.fillRect(0, 0, 512, 256);
  for (const x of [47, 100, 247]) {
    c.fillStyle = "#f8f6e7";
    c.fillRect(x, 66, 29, 32);
    c.fillStyle = "#e0e5d8";
    c.fillRect(x, 100, 29, 22);
  }
  const reflection = new T.CanvasTexture(sky);
  reflection.colorSpace = T.SRGBColorSpace;
  reflection.mapping = T.EquirectangularReflectionMapping;
  return reflection;
}

/** Shared room textures and the tinted water-case glazing. */
export function roomFinishes(dispatcherLabel: string) {
  const outside = document.createElement("canvas");
  outside.width = 1536;
  outside.height = 256;
  const sky = outside.getContext("2d")!;
  const landscape = new T.CanvasTexture(outside);
  landscape.colorSpace = T.SRGBColorSpace;
  landscape.anisotropy = 4;
  const dayPane = new T.MeshBasicMaterial({
    map: landscape,
    toneMapped: false,
  });
  const effects = windowWeather(dayPane);
  let lastPeriod: Daypart | undefined;
  let lastWeather: Weather | undefined;
  let lastSkin: OfficeSkin | undefined;
  function setSky(period: Daypart, weather: Weather, skin: OfficeSkin) {
    if (lastPeriod === period && lastWeather === weather && lastSkin === skin) return;
    paintWindowPanorama(sky, period, weather, skin);
    effects.set(weather, skin === "christmas", period === "night");
    landscape.needsUpdate = true;
    lastPeriod = period;
    lastWeather = weather;
    lastSkin = skin;
  }
  setSky("noon", "clear", "default");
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
    setSky,
    tickWindow: effects.tick,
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
