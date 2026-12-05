/** Radial and vertical proportions from the four shapes in the Moldy wardrobe. */
const shapes = {
  normal: [1, 1],
  tall: [0.9, 1.16],
  chubby: [1.14, 0.9],
  mini: [0.82, 0.84],
} as const;

export type MoldyShape = keyof typeof shapes;

export function bodyDimensions(shape: MoldyShape) {
  const [radial, vertical] = shapes[shape];
  const widthScale = 1.32 * radial;
  return {
    widthScale,
    heightScale: 1.32 * vertical,
    // The lathed mesh profile reaches 0.52 model units at its widest point.
    radius: 0.52 * widthScale,
  };
}
