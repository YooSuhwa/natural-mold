export const officeSkins = ["default", "christmas", "halloween"] as const;
export type OfficeSkin = (typeof officeSkins)[number];
