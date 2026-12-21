'use client'

import { useLayoutEffect, useState } from 'react'

type OnViewport<T> = (node: T, enteringCompact: boolean) => void

export function useComposerViewport<T extends HTMLElement = HTMLDivElement>(
  onResize?: OnViewport<T>,
) {
  const [node, setNode] = useState<T | null>(null)
  useLayoutEffect(() => {
    if (!node) return
    const viewport = window.visualViewport
    const resize = () => {
      const visible = viewport && Math.abs(viewport.scale - 1) < 0.01 ? viewport : null
      const height = visible?.height ?? window.innerHeight
      const top = visible?.offsetTop ?? 0
      const covered = Math.max(0, window.innerHeight - height - top)
      const compact = height <= 560
      const enteringCompact = compact && !node.hasAttribute('data-composer-compact')
      node.style.setProperty('--composer-visible-height', height + 'px')
      node.style.setProperty('--composer-visible-top', top + 'px')
      node.style.setProperty('--composer-keyboard-height', covered + 'px')
      node.toggleAttribute('data-composer-compact', compact)
      onResize?.(node, enteringCompact)
    }
    resize()
    window.addEventListener('resize', resize)
    viewport?.addEventListener('resize', resize)
    viewport?.addEventListener('scroll', resize)
    return () => {
      window.removeEventListener('resize', resize)
      viewport?.removeEventListener('resize', resize)
      viewport?.removeEventListener('scroll', resize)
    }
  }, [node, onResize])
  return setNode
}
