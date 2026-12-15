type Inline = {
  type: string
  value?: string
  children?: Inline[]
}
const citation = /\[doc[1-9][0-9]{0,5}(?::[^\[\]\n]{1,100})?\]/g
function markSources(parent: Inline) {
  if (
    !parent.children ||
    ['link', 'linkReference', 'definition', 'html', 'code', 'inlineCode'].includes(parent.type)
  )
    return
  const result: Inline[] = []
  for (const node of parent.children) {
    if (node.type !== 'text' || !node.value?.includes('[doc')) {
      markSources(node)
      result.push(node)
      continue
    }
    let offset = 0
    for (const found of node.value.matchAll(citation)) {
      const prefix = node.value.slice(offset, found.index)
      if (prefix) result.push({ type: 'text', value: prefix })
      const reference = {
        type: 'emphasis',
        data: { hName: 'sup' },
        children: [{ type: 'text', value: found[0] }],
      }
      result.push(reference)
      offset = found.index + found[0].length
    }
    if (offset === 0) result.push(node)
    else if (offset < node.value.length)
      result.push({ type: 'text', value: node.value.slice(offset) })
  }
  parent.children = result
}
export function remarkDocumentCitations() {
  return markSources
}
