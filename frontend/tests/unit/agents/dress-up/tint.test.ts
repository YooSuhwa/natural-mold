import { tints } from '@moldy/moldy-character/appearance'
import {
  hexToOklch,
  isTint,
  mixTint,
  oklchToHex,
  readTint,
  tintShades,
} from '@/lib/agents/dress-up/tint'

const channels = (hex: string) => [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16))
const spread = (hex: string) => Math.max(...channels(hex)) - Math.min(...channels(hex))

describe('color conversion', () => {
  it('returns the same color after a round trip', () => {
    for (const hex of [...tints, '#000000', '#ffffff', '#ff0000', '#00ff00', '#0000ff', '#336699'])
      expect(oklchToHex(hexToOklch(hex))).toBe(hex)
  })

  it('keeps the lightness of a color the screen cannot show instead of clipping it', () => {
    const vivid = { l: 0.7, c: 0.4, h: 150 }
    const shown = hexToOklch(oklchToHex(vivid))
    expect(Math.abs(shown.l - vivid.l)).toBeLessThan(0.01)
    expect(Math.abs(shown.h - vivid.h)).toBeLessThan(3)
  })
})

describe('mixed colors', () => {
  it('can be read back into nearly the same hue and depth', () => {
    for (let hue = 0; hue < 360; hue += 15)
      for (const depth of [0, 0.25, 0.5, 0.75, 1]) {
        const read = readTint(mixTint({ hue, depth }))
        const turn = Math.abs(read.hue - hue)
        expect(Math.min(turn, 360 - turn)).toBeLessThanOrEqual(3)
        expect(Math.abs(read.depth - depth)).toBeLessThan(0.02)
      }
  })

  it('keeps colors outside the sliders within their ends', () => {
    expect(readTint('#000000').depth).toBe(1)
    expect(readTint('#ffffff').depth).toBe(0)
  })

  it('accepts only a full color code', () => {
    expect(isTint('#7cbcf0')).toBe(true)
    expect(isTint('#7CBCF0')).toBe(true)
    for (const wrong of ['', '#7cb', '7cbcf0', '#7cbcfg', '#7cbcf00', ' #7cbcf0'])
      expect(isTint(wrong)).toBe(false)
  })
})

describe('tintShades', () => {
  it('stays grey for a grey body and takes on the hue of a colored one', () => {
    for (const dark of [false, true]) {
      const grey = tintShades('#9a9a9a', dark)
      const blue = tintShades('#7cbcf0', dark)
      for (const part of ['glow', 'wall', 'cell', 'cellActive', 'disc', 'side'] as const) {
        expect(spread(grey[part])).toBeLessThanOrEqual(2)
        expect(spread(blue[part])).toBeGreaterThan(2)
      }
    }
  })

  it('is light in light mode and dark in dark mode', () => {
    for (const tint of tints) {
      expect(hexToOklch(tintShades(tint, false).cell).l).toBeGreaterThan(0.9)
      expect(hexToOklch(tintShades(tint, true).cell).l).toBeLessThan(0.4)
    }
  })
})
