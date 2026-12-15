type TextRun = { text: string; x: number; y: number; w: number; h: number }
function valid(run: TextRun) {
  return (
    run &&
    typeof run.text === 'string' &&
    run.text.length <= 4000 &&
    [run.x, run.y, run.w, run.h].every(Number.isFinite) &&
    run.w > 0 &&
    run.h > 0
  )
}

export function layoutHangulText(layer: SVGSVGElement, svg: string, layout: () => string) {
  layer.replaceChildren()
  const bounds = svg.match(/viewBox="0 0 ([\d.]+) ([\d.]+)"/)
  if (!bounds) return
  try {
    const raw = layout()
    if (raw.length > 2000000) return
    const { runs } = JSON.parse(raw)
    if (!Array.isArray(runs) || runs.length > 3000) return
    layer.setAttribute('viewBox', '0 0 ' + bounds[1] + ' ' + bounds[2])
    const fragment = document.createDocumentFragment()
    for (const run of runs) {
      if (!valid(run)) continue
      const text = document.createElementNS('http://www.w3.org/2000/svg', 'text')
      text.setAttribute('x', String(run.x))
      text.setAttribute('y', String(run.y + run.h * 0.86))
      text.setAttribute('font-size', String(run.h))
      text.setAttribute('textLength', String(run.w))
      text.setAttribute('lengthAdjust', 'spacingAndGlyphs')
      text.textContent = run.text
      fragment.append(text)
    }
    layer.append(fragment)
  } catch {
    layer.replaceChildren()
  }
}
