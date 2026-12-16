type KnownTouchTarget = { selector: string; count: number; height: number; width?: number }

export type DesignInspection = {
  checkText?: boolean
  knownTouchTargets?: KnownTouchTarget[]
  knownTitle?: { selector: string; width: number; text: string }
}

export function inspectDesign(root: HTMLElement | SVGElement, options?: DesignInspection | void) {
  const targetSize = matchMedia('(pointer: coarse)').matches ? 44 : 24
  const fonts = new Set<number>()
  const failures = new Set<string>()
  const shell = root.closest('.moldy-dialog-shell')
  if (shell) {
    const { left, right } = shell.getBoundingClientRect()
    const gutter = parseFloat(getComputedStyle(document.documentElement).fontSize)
    if (left < gutter - 1 || right > innerWidth - gutter + 1)
      failures.add('dialog outside 1rem gutters')
  }
  const knownTargets = new Map<Element, KnownTouchTarget>()
  for (const target of options?.knownTouchTargets ?? []) {
    const matches = root.querySelectorAll(target.selector)
    if (matches.length === target.count) matches.forEach((node) => knownTargets.set(node, target))
  }
  const title = options?.knownTitle
  const headings = title?.width === innerWidth ? root.querySelectorAll(title.selector) : null
  const reviewedHeading = headings?.length === 1 ? headings[0] : null
  let titleOverflow = 0
  const clipped = (axis: string) => axis === 'hidden' || axis === 'clip'
  const scrolls = (axis: string) => axis === 'auto' || axis === 'scroll'

  function inspectText(node: Element) {
    const range = document.createRange()
    for (const child of node.childNodes) {
      if (child.nodeType !== Node.TEXT_NODE || !child.textContent?.trim()) continue
      range.selectNodeContents(child)
      const lines = Array.from(range.getClientRects())
      let checkX = true
      let checkY = true
      for (let parent: Element | null = node; parent; parent = parent.parentElement) {
        const style = getComputedStyle(parent)
        if (style.overflowX === 'visible' && style.overflowY === 'visible') continue
        const box = parent.getBoundingClientRect()
        const cutX =
          checkX &&
          clipped(style.overflowX) &&
          lines.some((r) => r.left < box.left - 1 || r.right > box.right + 1)
        const cutY =
          checkY &&
          clipped(style.overflowY) &&
          lines.some((r) => r.top < box.top - 1 || r.bottom > box.bottom + 1)
        if (
          cutX &&
          !cutY &&
          parent === node &&
          style.textOverflow === 'ellipsis' &&
          style.whiteSpace === 'nowrap' &&
          node.matches('button[role="combobox"][aria-expanded="false"] > span.truncate')
        ) {
          checkX = false
          continue
        }
        if (
          cutX &&
          !cutY &&
          parent === root &&
          node === reviewedHeading &&
          lines.every((r) => r.left >= box.left - 1) &&
          node.textContent === title?.text
        ) {
          titleOverflow = Math.max(...lines.map((r) => r.right - box.left))
          checkX = false
          continue
        }
        if (cutX || cutY) {
          failures.add('clipped text ' + node.tagName + ' inside ' + parent.tagName)
          break
        }
        if (scrolls(style.overflowX) && parent.scrollWidth > parent.clientWidth) checkX = false
        if (scrolls(style.overflowY) && parent.scrollHeight > parent.clientHeight) checkY = false
        if (!checkX && !checkY) break
      }
    }
  }
  let primaryCount = 0
  type Box = Pick<DOMRect, 'top' | 'right' | 'bottom' | 'left'>
  const targets: Array<{
    node: HTMLElement | SVGElement
    rect: Box
    visible: Box
    scroll: Element | null
  }> = []
  for (const node of [root, ...root.querySelectorAll<HTMLElement>('*')]) {
    if (
      node.closest('[hidden],.sr-only') ||
      !node.checkVisibility({ visibilityProperty: true, opacityProperty: true })
    )
      continue
    const style = getComputedStyle(node)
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
      if (options?.checkText) inspectText(node)
    }
    if (
      node.matches(
        'button,details > summary:first-of-type,a[href],[role=button],[role=link],[role=radio],[role=switch],[role=checkbox],[role=tab],[role=combobox],input:not([type=hidden]),textarea,select',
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
      const { left, right, top, bottom } = rect
      const visible = { left, right, top, bottom }
      let scroll: Element | null = null
      let canScrollY = false
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        const container = getComputedStyle(parent)
        if (container.overflowX === 'visible' && container.overflowY === 'visible') continue
        if (scrolls(container.overflowY)) {
          scroll ??= parent
          canScrollY ||= parent.scrollHeight > parent.clientHeight
        }
        const edge = parent.getBoundingClientRect()
        if (container.overflowX !== 'visible') {
          visible.left = Math.max(visible.left, edge.left)
          visible.right = Math.min(visible.right, edge.right)
          if (clipped(container.overflowX) && (left < edge.left - 1 || right > edge.right + 1))
            failures.add('clipped target ' + (node.dataset.slot ?? node.tagName))
        }
        if (container.overflowY !== 'visible') {
          visible.top = Math.max(visible.top, edge.top)
          visible.bottom = Math.min(visible.bottom, edge.bottom)
          if (
            !canScrollY &&
            clipped(container.overflowY) &&
            (top < edge.top - 1 || bottom > edge.bottom + 1)
          )
            failures.add('vertically clipped target ' + (node.dataset.slot ?? node.tagName))
        }
      }
      if (!node.matches(':disabled,[aria-disabled=true]') && style.pointerEvents !== 'none') {
        for (const prior of targets) {
          if (prior.node.contains(node)) continue
          const samePanel = scroll === prior.scroll
          const a = samePanel ? rect : visible
          const b = samePanel ? prior.rect : prior.visible
          const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left)
          const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)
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
      const known = knownTargets.get(node)
      const knownSize =
        targetSize === 44 &&
        rect.height === known?.height &&
        (known.width === undefined ? rect.width >= targetSize : rect.width === known.width)
      if (!knownSize && (rect.width < targetSize || rect.height < targetSize))
        failures.add(
          'small target ' +
            (node.dataset.slot ?? node.tagName) +
            ' ' +
            rect.width.toFixed(1) +
            '×' +
            rect.height.toFixed(1) +
            ' < ' +
            targetSize,
        )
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
  if (
    document.documentElement.scrollWidth > innerWidth ||
    root.scrollWidth > Math.max(root.clientWidth, Math.ceil(titleOverflow))
  ) {
    failures.add('horizontal overflow')
  }
  if (fonts.size > 7) failures.add('too many font sizes')
  return [...failures]
}
