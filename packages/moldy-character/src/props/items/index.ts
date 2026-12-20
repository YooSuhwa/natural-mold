import type { Recipe } from "../recipe-builder";
import * as faceHalfmoon from "./face/halfmoon";
import * as faceLabshield from "./face/labshield";
import * as faceLapidary from "./face/lapidary";
import * as faceStageMic from "./face/stage-mic";
import * as headTasselSquare from "./head/tassel-square";

export const RECIPE_ITEMS: Readonly<Record<string, Recipe>> = {
  "head/tassel-square": headTasselSquare.recipe,
  "face/halfmoon": faceHalfmoon.recipe,
  "face/labshield": faceLabshield.recipe,
  "face/lapidary": faceLapidary.recipe,
  "face/stage-mic": faceStageMic.recipe,
};
