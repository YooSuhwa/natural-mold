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

export function layoutHangulText(host: HTMLElement, svg: string, layout: () => string) {
  host.replaceChildren()
  const bounds = svg.match(/viewBox="0 0 ([\d.]+) ([\d.]+)"/)
  if (!bounds) return
  try {
    const raw = layout()
    if (raw.length > 2000000) return
    const { runs } = JSON.parse(raw)
    if (!Array.isArray(runs) || runs.length > 3000) return
    const layer = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    layer.setAttribute('width', '100%')
    layer.setAttribute('height', '100%')
    layer.setAttribute('viewBox', '0 0 ' + bounds[1] + ' ' + bounds[2])
    const lines: { text: SVGTextElement; run: TextRun }[] = []
    for (const run of runs) {
      if (!valid(run)) continue
      const text = document.createElementNS('http://www.w3.org/2000/svg', 'text')
      text.setAttribute('font-size', String(run.h))
      text.textContent = run.text
      layer.append(text)
      lines.push({ text, run })
    }
    host.append(layer)
    const widths = lines.map(({ text }) => text.getComputedTextLength())
    lines.forEach(({ text, run }, i) => {
      const scale = widths[i] > 0 ? run.w / widths[i] : 1
      text.setAttribute(
        'transform',
        `translate(${run.x} ${run.y + run.h * 0.86}) scale(${scale} 1)`,
      )
    })
  } catch {
    host.replaceChildren()
  }
}
