export const dayparts = ["morning", "noon", "evening", "night"] as const;
export type Daypart = (typeof dayparts)[number];

// The studio previews local time at fixed hours so reviews can compare the same light.
export const previewMinutes: Record<Daypart, number> = {
  morning: 8 * 60 + 10,
  noon: 12 * 60 + 15,
  evening: 18 * 60 + 40,
  night: 21 * 60 + 45,
};
