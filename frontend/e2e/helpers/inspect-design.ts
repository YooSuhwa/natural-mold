// This function runs directly in Chromium. Do not capture Node-side values.
export function inspectDesign(root: HTMLElement | SVGElement) {
  const targetSize = matchMedia('(pointer: coarse)').matches ? 44 : 24
  const fonts = new Set<number>()
  const failures = new Set<string>()
  if (document.documentElement.scrollWidth > innerWidth || root.scrollWidth > root.clientWidth) {
    failures.add('horizontal overflow')
  }
  let primaryCount = 0
  type Box = Pick<DOMRect, 'top' | 'right' | 'bottom' | 'left'>
  const targets: Array<{ node: HTMLElement; rect: Box; visible: Box; scroll: Element | null }> = []
  for (const node of root.querySelectorAll<HTMLElement>('*')) {
    if (
      node.closest('[hidden],.sr-only') ||
      !node.checkVisibility({ visibilityProperty: true, opacityProperty: true })
    )
      continue
    const style = getComputedStyle(node)
    // Base UI mirrors a visible control in a clipped native input for form submission.
    if (node.matches('input[aria-hidden="true"][tabindex="-1"]') && style.clipPath === 'inset(50%)')
      continue
    const rect = node.getBoundingClientRect()
    if (!rect.width || !rect.height) continue
    const primary =
      node.hasAttribute('data-primary-action') ||
      node.matches(':is(button,a[href],[role=button]).bg-primary-strong:not([aria-pressed])')
    if (primary && ++primaryCount > 1) failures.add('multiple primary actions')
    if (
      (node.matches('input,textarea,select') &&
        ((node as HTMLInputElement).value || node.getAttribute('placeholder'))) ||
      Array.from(node.childNodes).some(
        (n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim(),
      )
    ) {
      const size = parseFloat(style.fontSize)
      fonts.add(size)
      if (size < 12) failures.add('small type ' + size)
    }
    if (
      node.matches(
        'button,a[href],[role=button],[role=link],[role=radio],[role=switch],[role=checkbox],[role=tab],[role=combobox],input:not([type=hidden]),textarea,select',
      )
    ) {
      const inlineLink =
        node.matches('a[href]') &&
        style.display === 'inline' &&
        node.parentElement?.matches('p,li,span') &&
        Array.from(node.parentElement.childNodes).some(
          (n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim(),
        )
      if (inlineLink) continue
      // A scrolled-out control behind the fixed header cannot collide with it.
      // Keep checking its intrinsic size and horizontal clipping, even off screen.
      const { left, right, top, bottom } = rect
      const visible = { left, right, top, bottom }
      let scroll: Element | null = null
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        const container = getComputedStyle(parent)
        if (container.overflowX === 'visible' && container.overflowY === 'visible') continue
        if (container.overflowY === 'auto' || container.overflowY === 'scroll') scroll ??= parent
        const edge = parent.getBoundingClientRect()
        if (container.overflowX !== 'visible') {
          visible.left = Math.max(visible.left, edge.left)
          visible.right = Math.min(visible.right, edge.right)
          if (
            ['hidden', 'clip'].includes(container.overflowX) &&
            (left < edge.left - 1 || right > edge.right + 1)
          )
            failures.add('clipped target ' + (node.dataset.slot ?? node.tagName))
        }
        if (container.overflowY !== 'visible') {
          visible.top = Math.max(visible.top, edge.top)
          visible.bottom = Math.min(visible.bottom, edge.bottom)
        }
      }
      if (!node.matches(':disabled,[aria-disabled=true]') && style.pointerEvents !== 'none') {
        for (const prior of targets) {
          if (prior.node.contains(node)) continue
          // Inside one scrolling panel a collision remains when scrolled into view.
          // Across panels only the parts visible through both clips can overlap.
          const samePanel = scroll === prior.scroll
          const a = samePanel ? rect : visible
          const b = samePanel ? prior.rect : prior.visible
          const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left)
          const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)
          // Adjacent controls may share the one-pixel stroke at their boundary.
          if (overlapX > 1 && overlapY > 1)
            failures.add(
              'overlapping targets ' +
                (prior.node.dataset.slot ?? prior.node.tagName) +
                ' / ' +
                (node.dataset.slot ?? node.tagName),
            )
        }
        targets.push({ node, rect, visible, scroll })
      }
      if (rect.width < targetSize || rect.height < targetSize)
        failures.add('small target ' + (node.dataset.slot ?? node.tagName))
      if (rect.left < -1 || rect.right > innerWidth + 1)
        failures.add('clipped target ' + (node.dataset.slot ?? node.tagName))
    }
    if (innerWidth >= 480 && node.matches('[data-moldy-pilot="approvals"] [role=tab]')) {
      const range = document.createRange()
      range.selectNodeContents(node)
      if (range.getClientRects().length > 1) failures.add('wrapped approval tab')
    }
    if (style.transitionDuration.split(',').some((v) => parseFloat(v) > 0)) failures.add('motion')
  }
  if (fonts.size > 7) failures.add('too many font sizes')
  return [...failures]
}
