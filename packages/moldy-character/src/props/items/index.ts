import type { Recipe } from "../recipe-builder";
import * as faceAviator from "./face/aviator";
import * as faceBrowline from "./face/browline";
import * as faceButterflyClip from "./face/butterfly-clip";
import * as faceCateye from "./face/cateye";
import * as faceGinghamPatch from "./face/gingham-patch";
import * as faceHalfmoon from "./face/halfmoon";
import * as faceHoneycomb from "./face/honeycomb";
import * as faceKittenPaint from "./face/kitten-paint";
import * as faceLabshield from "./face/labshield";
import * as faceLapidary from "./face/lapidary";
import * as faceOrbital from "./face/orbital";
import * as facePeachPetals from "./face/peach-petals";
import * as faceStageMic from "./face/stage-mic";
import * as faceSwimGoggles from "./face/swim-goggles";
import * as handBrassBell from "./hand/brass-bell";
import * as handCalculator from "./hand/calculator";
import * as handCampLantern from "./hand/camp-lantern";
import * as handChartBoard from "./hand/chart-board";
import * as handClipboard from "./hand/clipboard";
import * as handDeskCalendar from "./hand/desk-calendar";
import * as handFieldJournal from "./hand/field-journal";
import * as handFireflyJar from "./hand/firefly-jar";
import * as handFoldedNewspaper from "./hand/folded-newspaper";
import * as handFoldingRule from "./hand/folding-rule";
import * as handFountainPen from "./hand/fountain-pen";
import * as handGlobe from "./hand/globe";
import * as handLaptop from "./hand/laptop";
import * as handMegaphone from "./hand/megaphone";
import * as handPadlock from "./hand/padlock";
import * as handPaintPalette from "./hand/paint-palette";
import * as handPaperFan from "./hand/paper-fan";
import * as handPicnicBasket from "./hand/picnic-basket";
import * as handPocketCassette from "./hand/pocket-cassette";
import * as handPocketCompass from "./hand/pocket-compass";
import * as handPottedSucculent from "./hand/potted-succulent";
import * as handSandTimer from "./hand/sand-timer";
import * as handSealedLetter from "./hand/sealed-letter";
import * as handSmallUkulele from "./hand/small-ukulele";
import * as handSmartphone from "./hand/smartphone";
import * as handSoftServe from "./hand/soft-serve";
import * as handStageMic from "./hand/stage-mic";
import * as handTapeCutter from "./hand/tape-cutter";
import * as handTrailMap from "./hand/trail-map";
import * as handTulipBouquet from "./hand/tulip-bouquet";
import * as handWateringCan from "./hand/watering-can";
import * as handWoodTambourine from "./hand/wood-tambourine";
import * as handWoodenStamp from "./hand/wooden-stamp";
import * as headDragonBonnet from "./head/dragon-bonnet";
import * as headFieldCap from "./head/field-cap";
import * as headHareBonnet from "./head/hare-bonnet";
import * as headMidnightWizard from "./head/midnight-wizard";
import * as headPaperSkiff from "./head/paper-skiff";
import * as headPolarAviator from "./head/polar-aviator";
import * as headRainBucket from "./head/rain-bucket";
import * as headRangerHat from "./head/ranger-hat";
import * as headRibbonBoater from "./head/ribbon-boater";
import * as headSailorCup from "./head/sailor-cup";
import * as headSilkAlice from "./head/silk-alice";
import * as headSkateHelmet from "./head/skate-helmet";
import * as headSleepingTassel from "./head/sleeping-tassel";
import * as headSwimCap from "./head/swim-cap";
import * as headTasselSquare from "./head/tassel-square";
import * as headTowelCoils from "./head/towel-coils";
import * as headVelvetTopper from "./head/velvet-topper";
import * as neckBerryKerchief from "./neck/berry-kerchief";
import * as neckClimbCarabiner from "./neck/climb-carabiner";
import * as neckClinicStethoscope from "./neck/clinic-stethoscope";
import * as neckCoinPouch from "./neck/coin-pouch";
import * as neckCometMedal from "./neck/comet-medal";
import * as neckDesertBolo from "./neck/desert-bolo";
import * as neckFieldBinoculars from "./neck/field-binoculars";
import * as neckFilmCamera from "./neck/film-camera";
import * as neckHoneySling from "./neck/honey-sling";
import * as neckLibraryPass from "./neck/library-pass";
import * as neckMoonLocket from "./neck/moon-locket";
import * as neckPetalCollar from "./neck/petal-collar";
import * as neckPocketWatch from "./neck/pocket-watch";
import * as neckPoppyPin from "./neck/poppy-pin";
import * as neckPostalSatchel from "./neck/postal-satchel";
import * as neckRiverPearls from "./neck/river-pearls";
import * as neckScallopPendant from "./neck/scallop-pendant";
import * as neckTidelineCollar from "./neck/tideline-collar";
import * as neckWatercolourApron from "./neck/watercolour-apron";
import * as topAcorn from "./top/top-acorn";
import * as topBells from "./top/top-bells";
import * as topCherries from "./top/top-cherries";
import * as topClover from "./top/top-clover";
import * as topFeather from "./top/top-feather";
import * as topFern from "./top/top-fern";
import * as topGinkgo from "./top/top-ginkgo";
import * as topLavender from "./top/top-lavender";
import * as topLotusLeaf from "./top/top-lotus-leaf";
import * as topMandarin from "./top/top-mandarin";
import * as topMaple from "./top/top-maple";
import * as topMushroom from "./top/top-mushroom";
import * as topPaperCrane from "./top/top-paper-crane";
import * as topPeach from "./top/top-peach";
import * as topPinwheel from "./top/top-pinwheel";
import * as topShell from "./top/top-shell";
import * as topStrawberry from "./top/top-strawberry";
import * as topSunflower from "./top/top-sunflower";
import * as topTulip from "./top/top-tulip";
import * as topWindkey from "./top/top-windkey";

export const RECIPE_ITEMS: Readonly<Record<string, Recipe>> = {
  "top/top-clover": topClover.recipe,
  "top/top-ginkgo": topGinkgo.recipe,
  "top/top-fern": topFern.recipe,
  "top/top-lotus-leaf": topLotusLeaf.recipe,
  "top/top-maple": topMaple.recipe,
  "top/top-bells": topBells.recipe,
  "top/top-sunflower": topSunflower.recipe,
  "top/top-tulip": topTulip.recipe,
  "top/top-lavender": topLavender.recipe,
  "top/top-cherries": topCherries.recipe,
  "top/top-mandarin": topMandarin.recipe,
  "top/top-acorn": topAcorn.recipe,
  "top/top-peach": topPeach.recipe,
  "top/top-strawberry": topStrawberry.recipe,
  "top/top-windkey": topWindkey.recipe,
  "top/top-paper-crane": topPaperCrane.recipe,
  "top/top-pinwheel": topPinwheel.recipe,
  "top/top-shell": topShell.recipe,
  "top/top-mushroom": topMushroom.recipe,
  "top/top-feather": topFeather.recipe,
  "head/tassel-square": headTasselSquare.recipe,
  "head/sailor-cup": headSailorCup.recipe,
  "head/ribbon-boater": headRibbonBoater.recipe,
  "head/velvet-topper": headVelvetTopper.recipe,
  "head/silk-alice": headSilkAlice.recipe,
  "head/sleeping-tassel": headSleepingTassel.recipe,
  "head/field-cap": headFieldCap.recipe,
  "head/rain-bucket": headRainBucket.recipe,
  "head/ranger-hat": headRangerHat.recipe,
  "head/polar-aviator": headPolarAviator.recipe,
  "head/swim-cap": headSwimCap.recipe,
  "head/skate-helmet": headSkateHelmet.recipe,
  "head/midnight-wizard": headMidnightWizard.recipe,
  "head/paper-skiff": headPaperSkiff.recipe,
  "head/towel-coils": headTowelCoils.recipe,
  "head/hare-bonnet": headHareBonnet.recipe,
  "head/dragon-bonnet": headDragonBonnet.recipe,
  "face/halfmoon": faceHalfmoon.recipe,
  "face/labshield": faceLabshield.recipe,
  "face/lapidary": faceLapidary.recipe,
  "face/stage-mic": faceStageMic.recipe,
  "face/aviator": faceAviator.recipe,
  "face/cateye": faceCateye.recipe,
  "face/browline": faceBrowline.recipe,
  "face/honeycomb": faceHoneycomb.recipe,
  "face/swim-goggles": faceSwimGoggles.recipe,
  "face/peach-petals": facePeachPetals.recipe,
  "face/orbital": faceOrbital.recipe,
  "face/gingham-patch": faceGinghamPatch.recipe,
  "face/kitten-paint": faceKittenPaint.recipe,
  "face/butterfly-clip": faceButterflyClip.recipe,
  "neck/clinic-stethoscope": neckClinicStethoscope.recipe,
  "neck/field-binoculars": neckFieldBinoculars.recipe,
  "neck/film-camera": neckFilmCamera.recipe,
  "neck/library-pass": neckLibraryPass.recipe,
  "neck/pocket-watch": neckPocketWatch.recipe,
  "neck/postal-satchel": neckPostalSatchel.recipe,
  "neck/watercolour-apron": neckWatercolourApron.recipe,
  "neck/coin-pouch": neckCoinPouch.recipe,
  "neck/berry-kerchief": neckBerryKerchief.recipe,
  "neck/tideline-collar": neckTidelineCollar.recipe,
  "neck/petal-collar": neckPetalCollar.recipe,
  "neck/river-pearls": neckRiverPearls.recipe,
  "neck/desert-bolo": neckDesertBolo.recipe,
  "neck/comet-medal": neckCometMedal.recipe,
  "neck/poppy-pin": neckPoppyPin.recipe,
  "neck/moon-locket": neckMoonLocket.recipe,
  "neck/climb-carabiner": neckClimbCarabiner.recipe,
  "neck/scallop-pendant": neckScallopPendant.recipe,
  "neck/honey-sling": neckHoneySling.recipe,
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
  "hand/chart-board": handChartBoard.recipe,
  "hand/calculator": handCalculator.recipe,
  "hand/globe": handGlobe.recipe,
  "hand/padlock": handPadlock.recipe,
  "hand/smartphone": handSmartphone.recipe,
  "hand/clipboard": handClipboard.recipe,
  "hand/desk-calendar": handDeskCalendar.recipe,
  "hand/megaphone": handMegaphone.recipe,
  "hand/folded-newspaper": handFoldedNewspaper.recipe,
  "hand/laptop": handLaptop.recipe,
  "hand/paper-fan": handPaperFan.recipe,
  "hand/watering-can": handWateringCan.recipe,
  "hand/tulip-bouquet": handTulipBouquet.recipe,
  "hand/potted-succulent": handPottedSucculent.recipe,
  "hand/firefly-jar": handFireflyJar.recipe,
  "hand/camp-lantern": handCampLantern.recipe,
  "hand/small-ukulele": handSmallUkulele.recipe,
  "hand/soft-serve": handSoftServe.recipe,
  "hand/wood-tambourine": handWoodTambourine.recipe,
  "hand/picnic-basket": handPicnicBasket.recipe,
};
