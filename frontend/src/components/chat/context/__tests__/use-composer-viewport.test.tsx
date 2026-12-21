import { render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { useComposerViewport } from '../use-composer-viewport'

function Panel({ open }: { open: boolean }) {
  const setPanel = useComposerViewport()
  return open ? <div role="dialog" ref={setPanel} /> : null
}

afterEach(() => {
  vi.unstubAllGlobals()
})

it('tracks a late-mounted panel through keyboard resize, scroll, dismissal and reopening', () => {
  vi.stubGlobal('innerHeight', 740)
  const viewport = Object.assign(new EventTarget(), { height: 740, offsetTop: 0, scale: 1 })
  vi.stubGlobal('visualViewport', viewport)
  const { rerender } = render(<Panel open={false} />)
  rerender(<Panel open />)
  const sheet = screen.getByRole('dialog')
  expect(sheet).not.toHaveAttribute('data-composer-compact')
  viewport.height = 360
  viewport.dispatchEvent(new Event('resize'))
  expect(sheet).toHaveAttribute('data-composer-compact')
  expect(sheet.style.getPropertyValue('--composer-visible-height')).toBe('360px')
  expect(sheet.style.getPropertyValue('--composer-keyboard-height')).toBe('380px')
  viewport.offsetTop = 20
  viewport.dispatchEvent(new Event('scroll'))
  expect(sheet.style.getPropertyValue('--composer-visible-top')).toBe('20px')
  expect(sheet.style.getPropertyValue('--composer-keyboard-height')).toBe('360px')
  rerender(<Panel open={false} />)
  viewport.height = 740
  viewport.offsetTop = 0
  viewport.dispatchEvent(new Event('resize'))
  expect(sheet.style.getPropertyValue('--composer-keyboard-height')).toBe('360px')
  rerender(<Panel open />)
  expect(screen.getByRole('dialog').style.getPropertyValue('--composer-keyboard-height')).toBe(
    '0px',
  )
})

it('leaves room for zoom without mistaking it for the keyboard', () => {
  vi.stubGlobal('innerHeight', 844)
  vi.stubGlobal(
    'visualViewport',
    Object.assign(new EventTarget(), { height: 422, offsetTop: 8, scale: 2 }),
  )
  render(<Panel open />)
  const sheet = screen.getByRole('dialog')
  expect(sheet).not.toHaveAttribute('data-composer-compact')
  expect(sheet.style.getPropertyValue('--composer-visible-height')).toBe('844px')
  expect(sheet.style.getPropertyValue('--composer-keyboard-height')).toBe('0px')
})

it('handles a resized browser without a separate visual viewport', () => {
  vi.stubGlobal('visualViewport', undefined)
  vi.stubGlobal('innerHeight', 844)
  render(<Panel open />)
  const sheet = screen.getByRole('dialog')
  vi.stubGlobal('innerHeight', 415)
  window.dispatchEvent(new Event('resize'))
  expect(sheet).toHaveAttribute('data-composer-compact')
  expect(sheet.style.getPropertyValue('--composer-visible-height')).toBe('415px')
  expect(sheet.style.getPropertyValue('--composer-keyboard-height')).toBe('0px')
})
