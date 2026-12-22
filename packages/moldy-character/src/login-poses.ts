import type { Appearance } from "./appearance";
import { STROKE } from "./motion/login";

export const LOGIN_ID = "moldy-login";

export const LOGIN_APPEARANCE: Appearance = {
  tint: "#97e1ca",
  shape: "normal",
  top: "sprout",
  head: "none",
  face: "none",
  neck: "none",
  hand: "none",
};

export const LOGIN_POSE_SIZE = 584;

const COLUMNS = ["left", "center", "right"] as const;
const ROWS = ["down", "middle", "up"] as const;

export type LoginLookImage = `look-${(typeof COLUMNS)[number]}-${(typeof ROWS)[number]}`;
export type LoginPoseImage = "idle" | "typing" | "covered" | "revealed" | LoginLookImage;

export interface LoginPoseInput {
  gaze?: { x: number; y: number };
  covered?: boolean;
  revealed?: boolean;
  typing?: boolean;
}

const step = (value: number) => Math.round(Math.max(-1, Math.min(1, Number.isFinite(value) ? value : 0))) + 1;

export function loginLookImage(x: number, y: number): LoginLookImage {
  return `look-${COLUMNS[step(x)]}-${ROWS[step(y)]}`;
}

export const TYPING_GAZE = { x: 0, y: -1 } as const;
export const LOGIN_TYPING_PEAK = STROKE / 2;

export const LOGIN_POSE_IMAGES: readonly LoginPoseImage[] = [
  "idle",
  ...ROWS.flatMap((row) => COLUMNS.map((column) => `look-${column}-${row}` as const)),
  "typing",
  "covered",
  "revealed",
];

export function loginPoseInput(image: LoginPoseImage): LoginPoseInput {
  if (image === "covered") return { covered: true };
  if (image === "revealed") return { covered: true, revealed: true };
  if (image === "typing") return { gaze: TYPING_GAZE, typing: true };
  if (image === "idle") return {};
  const [, column, row] = image.split("-");
  return {
    gaze: {
      x: COLUMNS.indexOf(column as (typeof COLUMNS)[number]) - 1,
      y: ROWS.indexOf(row as (typeof ROWS)[number]) - 1,
    },
  };
}
