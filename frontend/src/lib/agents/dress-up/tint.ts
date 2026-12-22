export interface Oklch {
  l: number
  c: number
  h: number
}

const toLinear = (value: number) =>
  value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
const toGamma = (value: number) =>
  value <= 0.0031308 ? 12.92 * value : 1.055 * value ** (1 / 2.4) - 0.055

export function hexToOklch(hex: string): Oklch {
  const value = Number.parseInt(hex.slice(1), 16)
  const [r, g, b] = [value >> 16, value >> 8, value].map((channel) =>
    toLinear((channel & 255) / 255),
  )
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  const x = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const y = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return {
    l: 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    c: Math.hypot(x, y),
    h: ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360,
  }
}

function toRgb({ l, c, h }: Oklch) {
  const x = c * Math.cos((h * Math.PI) / 180)
  const y = c * Math.sin((h * Math.PI) / 180)
  const long = (l + 0.3963377774 * x + 0.2158037573 * y) ** 3
  const medium = (l - 0.1055613458 * x - 0.0638541728 * y) ** 3
  const short = (l - 0.0894841775 * x - 1.291485548 * y) ** 3
  return [
    4.0767416621 * long - 3.3077115913 * medium + 0.2309699292 * short,
    -1.2684380046 * long + 2.6097574011 * medium - 0.3413193965 * short,
    -0.0041960863 * long - 0.7034186147 * medium + 1.707614701 * short,
  ]
}

export function oklchToHex(color: Oklch): string {
  let chroma = color.c
  let channels = toRgb(color)
  while (chroma > 0 && channels.some((value) => value < -0.0005 || value > 1.0005)) {
    chroma = Math.max(0, chroma - 0.004)
    channels = toRgb({ ...color, c: chroma })
  }
  const hex = channels.map((value) =>
    Math.round(Math.min(1, toGamma(Math.max(0, value))) * 255)
      .toString(16)
      .padStart(2, '0'),
  )
  return '#' + hex.join('')
}

export interface TintMix {
  hue: number
  depth: number
}

const LIGHTEST = 0.9
const DARKEST = 0.6

export function mixTint({ hue, depth }: TintMix): string {
  return oklchToHex({
    l: LIGHTEST + (DARKEST - LIGHTEST) * depth,
    c: 0.06 + 0.1 * depth ** 0.8,
    h: hue,
  })
}

export function readTint(tint: string): TintMix {
  const { l, h } = hexToOklch(tint)
  const depth = (LIGHTEST - l) / (LIGHTEST - DARKEST)
  return { hue: Math.round(h) % 360, depth: Math.min(1, Math.max(0, depth)) }
}

export function isTint(value: string): boolean {
  return /^#[0-9a-f]{6}$/i.test(value)
}

export interface TintShades {
  glow: string
  wall: string
  cell: string
  cellActive: string
  disc: string
  side: string
  shade: number
}

export function tintShades(tint: string, dark: boolean): TintShades {
  const { c, h } = hexToOklch(tint)
  const strength = Math.min(1, c / 0.1)
  const tone = (l: number, chroma: number) => oklchToHex({ l, c: chroma * strength, h })
  if (dark)
    return {
      glow: tone(0.36, 0.036),
      wall: tone(0.23, 0.03),
      cell: tone(0.31, 0.022),
      cellActive: tone(0.36, 0.03),
      disc: tone(0.43, 0.045),
      side: tone(0.31, 0.035),
      shade: 0.24,
    }
  return {
    glow: tone(0.988, 0.012),
    wall: tone(0.922, 0.05),
    cell: tone(0.968, 0.016),
    cellActive: tone(0.945, 0.03),
    disc: tone(0.985, 0.014),
    side: tone(0.88, 0.06),
    shade: 0.1,
  }
}
