import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { watchWindowClosed } from '../window-open'

describe('watchWindowClosed', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('reports a closed window once it reads closed on two polls in a row', () => {
    const popup = { closed: false }
    const onClosed = vi.fn()
    watchWindowClosed(popup as unknown as Window, onClosed, 500)

    vi.advanceTimersByTime(1000)
    expect(onClosed).not.toHaveBeenCalled()
    popup.closed = true
    vi.advanceTimersByTime(500)
    expect(onClosed).not.toHaveBeenCalled()
    vi.advanceTimersByTime(500)
    expect(onClosed).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(5000)
    expect(onClosed).toHaveBeenCalledTimes(1)
  })

  it('stops watching when asked', () => {
    const popup = { closed: true }
    const onClosed = vi.fn()
    const stop = watchWindowClosed(popup as unknown as Window, onClosed, 500)
    stop()
    vi.advanceTimersByTime(5000)
    expect(onClosed).not.toHaveBeenCalled()
  })
})
