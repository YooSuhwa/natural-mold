export function browserMetrics(fallback, context, familyFor, baselineDrop) {
  if (!context) return fallback
  let cached
  function font(style) {
    const { bold, italic, fontSizePx: size, fontFamily } = style
    if (
      cached &&
      cached.name === fontFamily &&
      cached.size === size &&
      cached.bold === bold &&
      cached.italic === italic
    )
      return cached
    const family = familyFor(fontFamily)
    if (!Number.isFinite(size) || size <= 0 || size > 2048) return null
    context.font = `${italic ? 'italic ' : ''}${bold ? 'bold ' : ''}${size}px ${family}`
    const sample = context.measureText('Hg')
    const base = fallback.metrics(style)
    const drop = baselineDrop(family, size, bold, italic)
    const descent = sample.fontBoundingBoxDescent + drop
    const metrics =
      Number.isFinite(descent) && descent >= 0 && descent < size ? { ...base, descent } : base
    cached = { name: fontFamily, size, bold, italic, metrics }
    return cached
  }
  return {
    metrics(style) {
      return font(style)?.metrics ?? fallback.metrics(style)
    },
    measure(text, style) {
      if (!font(style)) return fallback.measure(text, style)
      context.fontKerning = style.kerning === false ? 'none' : 'normal'
      const width = context.measureText(text).width
      return Number.isFinite(width) ? width : fallback.measure(text, style)
    },
  }
}
