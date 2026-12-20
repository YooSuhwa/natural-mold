import type { Recipe } from "../recipe-builder";
import * as faceHalfmoon from "./face/halfmoon";
import * as faceLabshield from "./face/labshield";
import * as faceLapidary from "./face/lapidary";
import * as faceStageMic from "./face/stage-mic";
import * as handBrassBell from "./hand/brass-bell";
import * as handFieldJournal from "./hand/field-journal";
import * as handFoldingRule from "./hand/folding-rule";
import * as handFountainPen from "./hand/fountain-pen";
import * as handPaintPalette from "./hand/paint-palette";
import * as handPocketCassette from "./hand/pocket-cassette";
import * as handPocketCompass from "./hand/pocket-compass";
import * as handSandTimer from "./hand/sand-timer";
import * as handSealedLetter from "./hand/sealed-letter";
import * as handStageMic from "./hand/stage-mic";
import * as handTapeCutter from "./hand/tape-cutter";
import * as handTrailMap from "./hand/trail-map";
import * as handWoodenStamp from "./hand/wooden-stamp";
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
  "hand/brass-bell": handBrassBell.recipe,
  "hand/field-journal": handFieldJournal.recipe,
  "hand/folding-rule": handFoldingRule.recipe,
  "hand/fountain-pen": handFountainPen.recipe,
  "hand/paint-palette": handPaintPalette.recipe,
  "hand/pocket-cassette": handPocketCassette.recipe,
  "hand/pocket-compass": handPocketCompass.recipe,
  "hand/sand-timer": handSandTimer.recipe,
  "hand/sealed-letter": handSealedLetter.recipe,
  "hand/stage-mic": handStageMic.recipe,
  "hand/tape-cutter": handTapeCutter.recipe,
  "hand/trail-map": handTrailMap.recipe,
  "hand/wooden-stamp": handWoodenStamp.recipe,
};
