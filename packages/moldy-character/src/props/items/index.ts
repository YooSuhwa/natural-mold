import type { Recipe } from "../recipe-builder";
import * as faceHalfmoon from "./face/halfmoon";
import * as faceLabshield from "./face/labshield";
import * as faceLapidary from "./face/lapidary";
import * as faceStageMic from "./face/stage-mic";
import * as headTasselSquare from "./head/tassel-square";
import * as neckClinicStethoscope from "./neck/clinic-stethoscope";
import * as neckFieldBinoculars from "./neck/field-binoculars";
import * as neckFilmCamera from "./neck/film-camera";
import * as neckLibraryPass from "./neck/library-pass";
import * as neckPocketWatch from "./neck/pocket-watch";
import * as neckPostalSatchel from "./neck/postal-satchel";
import * as neckWatercolourApron from "./neck/watercolour-apron";

export const RECIPE_ITEMS: Readonly<Record<string, Recipe>> = {
  "head/tassel-square": headTasselSquare.recipe,
  "face/halfmoon": faceHalfmoon.recipe,
  "face/labshield": faceLabshield.recipe,
  "face/lapidary": faceLapidary.recipe,
  "face/stage-mic": faceStageMic.recipe,
  "neck/clinic-stethoscope": neckClinicStethoscope.recipe,
  "neck/field-binoculars": neckFieldBinoculars.recipe,
  "neck/film-camera": neckFilmCamera.recipe,
  "neck/library-pass": neckLibraryPass.recipe,
  "neck/pocket-watch": neckPocketWatch.recipe,
  "neck/postal-satchel": neckPostalSatchel.recipe,
  "neck/watercolour-apron": neckWatercolourApron.recipe,
};
