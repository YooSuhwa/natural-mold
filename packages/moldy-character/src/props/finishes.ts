import * as T from "three";
import type { MoldyKit } from "../kit";
import { RECIPE_FINISHES, type RecipeFinish } from "./recipe-builder";

export const OFFICE_FINISHES = {
  paint: { roughness: 0.83, metalness: 0 },
  plain: { roughness: 1, metalness: 0 },
  glass: { roughness: 1, metalness: 0, transparent: true, opacity: 0.6 },
  felt: { roughness: 0.96, sheen: 0.36, sheenColor: "#c5cd98", sheenRoughness: 0.91 },
} as const;

export type OfficeFinish = keyof typeof OFFICE_FINISHES;

export const RECIPE_FINISH_PRESETS: Readonly<Record<RecipeFinish, OfficeFinish>> = {
  matte: "paint",
  ceramic: "paint",
  metal: "paint",
  fabric: "felt",
  wood: "paint",
  leaf: "paint",
  lens: "glass",
  rubber: "plain",
  uncoated: "plain",
};

export function recipeMaterial(kit: MoldyKit, index: number): T.Material {
  const name = RECIPE_FINISHES[index] ?? RECIPE_FINISHES[0];
  const preset = RECIPE_FINISH_PRESETS[name];
  return kit.surface("prop-finish:" + name, () => {
    const base = { color: "#ffffff", vertexColors: true, side: preset === "glass" ? T.FrontSide : T.DoubleSide };
    if (preset === "felt") return new T.MeshPhysicalMaterial({ ...base, ...OFFICE_FINISHES.felt });
    return new T.MeshStandardMaterial({ ...base, ...OFFICE_FINISHES[preset] });
  });
}

export function recipeMaterials(kit: MoldyKit): T.Material[] {
  return RECIPE_FINISHES.map((_, index) => recipeMaterial(kit, index));
}
