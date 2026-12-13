import { withProtectedFileVersion } from '@/lib/api/protected-url'
import { clsx, type ClassValue } from 'clsx'
import { extendTailwindMerge } from 'tailwind-merge'
import { API_BASE } from '@/lib/api/client'

const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      z: [{ z: ['base', 'sticky', 'rail', 'popover', 'overlay', 'overlay-menu', 'toast'] }],
      duration: [{ duration: ['fast', 'base', 'slow', 'slower'] }],
    },
    theme: {
      text: ['caption', 'label', 'body', 'prose', 'title-sm', 'title', 'heading', 'display'],
      shadow: ['raised', 'overlay'],
    },
  },
})

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function resolveImageUrl(url: string | null | undefined): string | null {
  if (!url) return null
  if (
    url.startsWith('http://') ||
    url.startsWith('https://') ||
    url.startsWith('data:') ||
    url.startsWith('blob:')
  ) {
    return withProtectedFileVersion(url)
  }
  return withProtectedFileVersion(`${API_BASE}${url}`)
}

export function toggleSetItem<T>(set: Set<T>, item: T): Set<T> {
  const next = new Set(set)
  if (next.has(item)) next.delete(item)
  else next.add(item)
  return next
}

export function setsEqual<T>(a: Set<T>, b: Set<T>): boolean {
  if (a.size !== b.size) return false
  for (const item of a) if (!b.has(item)) return false
  return true
}

export function arraysEqual<T>(a: readonly T[], b: readonly T[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false
  }
  return true
}
