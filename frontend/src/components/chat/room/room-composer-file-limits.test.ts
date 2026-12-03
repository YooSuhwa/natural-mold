import { describe, expect, it } from 'vitest'

import { roomComposerFileLimits } from './room-composer-file-limits'

const pins = Array.from({ length: 16 }, (_, index) => `pin-${index}`)

describe('room composer file limits', () => {
  it('counts only visible version IDs and deduplicates a selected pinned version', () => {
    expect(roomComposerFileLimits(undefined, ['v1'], 'V1')).toEqual({
      visibleVersionCount: 1,
      violation: undefined,
    })
    expect(roomComposerFileLimits(pins, ['pin-0'], 'pin-4')).toEqual({
      visibleVersionCount: 16,
      violation: undefined,
    })
  })

  it('rejects an additional version beyond the combined assignment cap', () => {
    expect(roomComposerFileLimits(pins, [], 'later-version')).toEqual({
      visibleVersionCount: 17,
      violation: 'combinedFileLimit',
    })
    expect(roomComposerFileLimits(pins, ['later-version']).violation).toBe('combinedFileLimit')
  })

  it('applies the ten-version post cap even when the eleventh version is already pinned', () => {
    const selected = pins.slice(0, 10)
    expect(roomComposerFileLimits(pins, selected).violation).toBeUndefined()
    expect(roomComposerFileLimits(pins, selected, pins[10])).toEqual({
      visibleVersionCount: 16,
      violation: 'fileLimit',
    })
  })
})
