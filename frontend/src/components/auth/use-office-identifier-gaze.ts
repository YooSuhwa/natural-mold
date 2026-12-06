import { useContext, useRef, type DOMAttributes } from 'react'
import { OfficeSproutSignals } from './office-sprout-signals'

/** Read the public identifier's caret inside its form. The portrait receives screen coordinates. */
export function useOfficeIdentifierGaze(): DOMAttributes<HTMLInputElement> | undefined {
  const sprout = useContext(OfficeSproutSignals)
  const measure = useRef<CanvasRenderingContext2D | null>(null)
  const caret = useRef({ offset: 0, length: 0 })

  function aim(input: HTMLInputElement, pointerX?: number, navigation?: string) {
    if (
      !sprout ||
      !(input.type === 'email' || (input.type === 'text' && input.autocomplete === 'username'))
    )
      return
    const box = input.getBoundingClientRect()
    const style = window.getComputedStyle(input)
    const left = box.left + parseFloat(style.paddingInlineStart)
    const right = box.right - parseFloat(style.paddingInlineEnd)
    measure.current ??= document.createElement('canvas').getContext('2d')
    const ctx = measure.current
    if (!ctx) {
      sprout.lookAt(left, box.top + box.height / 2)
      return
    }
    ctx.font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily
    // Native email inputs do not expose selectionStart. Track public-field pointer,
    // text edits and caret keys here; only bounded screen coordinates leave the form.
    const text = input.value
    let offset = Math.max(
      0,
      Math.min(text.length, caret.current.offset + text.length - caret.current.length),
    )
    const advance = (end: number) => ctx.measureText(text.slice(0, end)).width
    if (pointerX !== undefined) {
      const target = pointerX - left + input.scrollLeft
      let low = 0,
        high = text.length
      while (low < high) {
        const mid = Math.floor((low + high) / 2)
        if ((advance(mid) + advance(mid + 1)) / 2 < target) low = mid + 1
        else high = mid
      }
      offset = low
    }
    if (navigation === 'Home') offset = 0
    if (navigation === 'End') offset = text.length
    if (navigation === 'ArrowLeft') offset = Math.max(0, offset - 1)
    if (navigation === 'ArrowRight') offset = Math.min(text.length, offset + 1)
    // LDAP identifiers use a native text input and expose the exact selection.
    offset = input.selectionStart ?? offset
    caret.current = { offset, length: text.length }
    sprout.lookAt(
      Math.min(right, Math.max(left, left + advance(offset) - input.scrollLeft)),
      box.top + box.height / 2,
    )
  }

  if (!sprout) return undefined
  return {
    onFocus: (event) => aim(event.currentTarget),
    onInput: (event) => aim(event.currentTarget),
    onPointerUp: (event) => aim(event.currentTarget, event.clientX),
    onKeyUp: (event) => {
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key))
        aim(event.currentTarget, undefined, event.key)
    },
  }
}
