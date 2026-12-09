const HIGHLIGHT_MATCH = 'moldy-search-match'
const HIGHLIGHT_CURRENT = 'moldy-search-current'

function isNonBodyText(node: Node): boolean {
  const parent = node.parentElement
  if (!parent) return false
  return (
    parent.closest('[data-moldy-message-meta-row="true"]') !== null ||
    parent.closest('.sr-only') !== null
  )
}

function matchRangesInElement(element: Element, needle: string): Range[] {
  const ranges: Range[] = []
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) =>
      isNonBodyText(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
  })
  let node = walker.nextNode()
  while (node) {
    const lower = (node.textContent ?? '').toLowerCase()
    let index = lower.indexOf(needle)
    while (index !== -1) {
      const range = document.createRange()
      range.setStart(node, index)
      range.setEnd(node, index + needle.length)
      ranges.push(range)
      index = lower.indexOf(needle, index + needle.length)
    }
    node = walker.nextNode()
  }
  return ranges
}

export function collectMatchRanges(
  query: string,
  root: ParentNode = document,
): Map<string, Range[]> {
  const map = new Map<string, Range[]>()
  const needle = query.trim().toLowerCase()
  if (!needle) return map
  root.querySelectorAll('[data-moldy-message-id]').forEach((el) => {
    const id = el.getAttribute('data-moldy-message-id')
    if (!id) return
    const ranges = matchRangesInElement(el, needle)
    if (ranges.length > 0) map.set(id, ranges)
  })
  return map
}

function highlightApiSupported(): boolean {
  return (
    typeof Highlight !== 'undefined' && typeof CSS !== 'undefined' && CSS.highlights !== undefined
  )
}

export function applySearchHighlights(
  rangeMap: ReadonlyMap<string, readonly Range[]>,
  currentId: string | undefined,
): void {
  if (!highlightApiSupported()) return
  const matchHighlight = new Highlight()
  const currentHighlight = new Highlight()
  for (const [id, ranges] of rangeMap) {
    const target = id === currentId ? currentHighlight : matchHighlight
    for (const range of ranges) target.add(range)
  }
  CSS.highlights.set(HIGHLIGHT_MATCH, matchHighlight)
  CSS.highlights.set(HIGHLIGHT_CURRENT, currentHighlight)
}

export function clearSearchHighlights(): void {
  if (!highlightApiSupported()) return
  CSS.highlights.delete(HIGHLIGHT_MATCH)
  CSS.highlights.delete(HIGHLIGHT_CURRENT)
}
