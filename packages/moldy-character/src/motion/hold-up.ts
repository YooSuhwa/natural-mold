export type HoldUpPoint = readonly [number, number, number];

export const HOLD_UP: { readonly hands: readonly [HoldUpPoint, HoldUpPoint] } = {
  hands: [
    [-0.16, 0.2, 0.74],
    [0.16, 0.24, 0.74],
  ],
};
