import type { TintShades } from '@/lib/agents/dress-up/tint'

export function cssVariables(values: Record<string, string>) {
  return (node: HTMLElement | null) => {
    for (const [name, value] of Object.entries(values)) node?.style.setProperty(name, value)
  }
}

export function shadeVariables({ glow, wall, cell, cellActive }: TintShades) {
  return cssVariables({
    '--dress-up-glow': glow,
    '--dress-up-wall': wall,
    '--dress-up-cell': cell,
    '--dress-up-cell-active': cellActive,
  })
}
