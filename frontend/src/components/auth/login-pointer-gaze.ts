export type PointerTarget = { x: number; y: number } | null

export interface PointerGaze {
  subscribe(listener: (target: PointerTarget) => void): () => void
}

export function createPointerGaze(): PointerGaze & {
  attach(locate: () => DOMRect | undefined): () => void
} {
  const listeners = new Set<(target: PointerTarget) => void>()
  const emit = (target: PointerTarget) => listeners.forEach((listener) => listener(target))
  return {
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    attach(locate) {
      let frame = 0
      let pending: { x: number; y: number } | null = null
      const flush = () => {
        frame = 0
        const bounds = locate()
        if (!pending || !bounds?.width || !listeners.size) return
        const reach = Math.max(260, bounds.width * 2.5)
        const normalized = (value: number) => Math.max(-1, Math.min(1, value / reach))
        emit({
          x: normalized(pending.x - bounds.left - bounds.width / 2),
          y: normalized(pending.y - bounds.top - bounds.height / 2),
        })
      }
      const move = (event: PointerEvent) => {
        if (event.pointerType === 'touch' && !event.isPrimary) return
        pending = { x: event.clientX, y: event.clientY }
        frame ||= window.requestAnimationFrame(flush)
      }
      const release = (event: PointerEvent) => {
        if (event.pointerType !== 'touch' && event.type !== 'pointerout') return
        if (event.type === 'pointerout' && event.relatedTarget) return
        pending = null
        window.cancelAnimationFrame(frame)
        frame = 0
        emit(null)
      }
      const options = { passive: true }
      window.addEventListener('pointermove', move, options)
      window.addEventListener('pointerdown', move, options)
      window.addEventListener('pointerup', release, options)
      window.addEventListener('pointercancel', release, options)
      document.addEventListener('pointerout', release, options)
      return () => {
        window.cancelAnimationFrame(frame)
        window.removeEventListener('pointermove', move)
        window.removeEventListener('pointerdown', move)
        window.removeEventListener('pointerup', release)
        window.removeEventListener('pointercancel', release)
        document.removeEventListener('pointerout', release)
      }
    },
  }
}
