import { useMemo } from 'react'
import { useTheme } from 'next-themes'
import { tintShades } from '@/lib/agents/dress-up/tint'

export function useTintShades(tint: string) {
  const { resolvedTheme } = useTheme()
  const dark = resolvedTheme === 'dark'
  return useMemo(() => tintShades(tint, dark), [tint, dark])
}
