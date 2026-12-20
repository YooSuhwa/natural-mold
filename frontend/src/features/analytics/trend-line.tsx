import { useLayoutEffect, useRef } from 'react'

export function TrendLine({
  values,
  selected,
  min: lower,
  max: upper,
}: {
  values: (number | null)[]
  selected?: number
  min?: number
  max?: number
}) {
  const ref = useRef<HTMLCanvasElement>(null)
  const compact = selected === undefined
  useLayoutEffect(() => {
    const canvas = ref.current
    if (!canvas) return
    const draw = () => {
      const ctx = canvas.getContext('2d')
      if (!ctx) return
      const width = canvas.clientWidth
      const height = canvas.clientHeight
      const ratio = window.devicePixelRatio
      canvas.width = Math.round(width * ratio)
      canvas.height = Math.round(height * ratio)
      ctx.scale(ratio, ratio)
      const numbers = values.filter((value) => value !== null)
      const min = lower ?? Math.min(0, ...numbers)
      const max = upper ?? Math.max(0, ...numbers)
      const x = (index: number) =>
        compact
          ? 2 + ((width - 4) * index) / Math.max(1, values.length - 1)
          : (width * (index + 0.5)) / values.length
      ctx.strokeStyle = ctx.fillStyle = getComputedStyle(canvas).color
      if (selected !== undefined) {
        ctx.setLineDash([3, 4])
        ctx.beginPath()
        ctx.moveTo(x(selected), 0)
        ctx.lineTo(x(selected), height)
        ctx.stroke()
        ctx.setLineDash([])
      }
      ctx.lineWidth = 2
      ctx.beginPath()
      const inset = compact ? 2 : 6
      values.forEach((value, i) => {
        if (value === null) return
        const y = height - inset - ((height - 2 * inset) * (value - min)) / (max - min || 1)
        if (values[i - 1] == null) ctx.moveTo(x(i), y)
        else ctx.lineTo(x(i), y)
        const radius = compact ? 1 : 3
        ctx.fillRect(x(i) - radius, y - radius, radius * 2, radius * 2)
      })
      ctx.stroke()
    }
    const size = new ResizeObserver(draw)
    size.observe(canvas)
    const theme = new MutationObserver(draw)
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
    draw()
    return () => {
      size.disconnect()
      theme.disconnect()
    }
  }, [values, selected, compact, lower, upper])
  return (
    <canvas
      ref={ref}
      aria-hidden="true"
      className={
        compact
          ? 'inline-block h-7 w-24 text-primary-strong-text'
          : 'pointer-events-none absolute inset-x-0 top-0 h-24 w-full text-primary-strong-text'
      }
    />
  )
}
