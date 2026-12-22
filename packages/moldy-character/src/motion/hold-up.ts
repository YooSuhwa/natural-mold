export type HoldUpPoint = readonly [number, number, number];

export const HOLD_UP: { readonly hands: readonly [HoldUpPoint, HoldUpPoint] } = {
  hands: [
    [-0.22, 0.2, 0.6],
    [0.22, 0.22, 0.6],
  ],
};
