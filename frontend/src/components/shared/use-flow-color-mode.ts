'use client'

import { useTheme } from 'next-themes'

export function useFlowColorMode(): 'light' | 'dark' {
  const { resolvedTheme } = useTheme()
  return resolvedTheme === 'dark' ? 'dark' : 'light'
}
