export * from "./character/jelly-hand";
export * from "./character/model";
export * from "./character/shape";
export * from "./character/surface";
export * from "./character/wardrobe";
export { createEmployee as createMoldy } from "./character/model";
export { MoldyKit, type HolidaySkin } from "./kit";
export { itemsFor, type CatalogItem, type Slot } from "./catalog";
export {
  createStage,
  type MoldyStage,
  type StageOptions,
  type StagePreset,
} from "./stage/presets";
export { AVATAR_FRAMING } from "./stage/avatar-camera";
export { stageEnvironment, type MoldyCharacter } from "./stage/scene";
export {
  AVATAR_BACKGROUND_CONTRAST,
  AVATAR_BACKGROUNDS,
  CAPTURE_KEEP_MS,
  CAPTURE_MIN_COVERAGE,
  CAPTURE_SIZE,
  CAPTURE_TIME,
  CAPTURE_TIMEOUT_MS,
  CAPTURE_VERSION,
  CaptureError,
  avatarBackground,
  capture,
  colorDistance,
  releaseCaptureStage,
  type CaptureFailure,
  type CaptureItem,
  type CaptureSpec,
} from "./capture";
export { HOLD_UP } from "./motion/hold-up";
export { GESTURES, type Gesture, type GestureCurve } from "./motion/gestures";
export { type LoginReaction } from "./motion/login";
export { type GazeSource, type GazeTarget } from "./motion/gaze";
export * from "./login-poses";
export { STATES, type ConversationState } from "./motion/states";
export { HABIT_DURATION, wornHabit, type GearHabit, type GearSlot } from "./motion/habits";
