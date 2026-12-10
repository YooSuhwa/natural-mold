import { describe, expect, it } from 'vitest'

import { officeReturnPath, rememberOfficeReturn, takeOfficeReturn } from '@/lib/auth/office-return'
import { isSafeCallback } from '@/lib/hooks/useAuth'

describe('Office login destinations', () => {
  const room = '/office/rooms/0075cf3a-0615-4cb6-ac7b-b0bda7c8c48a'

  it('preserves the requested room across the IdP trip once per tab', () => {
    const storage = new Map<string, string>()
    const original = Object.getOwnPropertyDescriptor(window, 'sessionStorage')
    Object.defineProperty(window, 'sessionStorage', {
      configurable: true,
      value: {
        setItem: (key: string, value: string) => storage.set(key, value),
        getItem: (key: string) => storage.get(key) ?? null,
        removeItem: (key: string) => storage.delete(key),
      },
    })
    try {
      rememberOfficeReturn(room)
      expect(takeOfficeReturn()).toBe(room)
      expect(takeOfficeReturn()).toBeNull()
      rememberOfficeReturn(room)
      rememberOfficeReturn(null)
      expect(takeOfficeReturn()).toBeNull()
    } finally {
      if (original) Object.defineProperty(window, 'sessionStorage', original)
      else Reflect.deleteProperty(window, 'sessionStorage')
    }
  })

  it('accepts only known Office routes for a document handoff', () => {
    for (const destination of [
      '/office/',
      '/office/rooms',
      room,
      '/office/studio?studioRoom=' + room.split('/').pop(),
    ]) {
      expect(officeReturnPath(destination)).toBe(destination)
    }
    for (const destination of [
      null,
      '/projects',
      '//external.test/office/',
      'https://external.test/office/',
      '/office/../projects',
      '/office/rooms/not-a-room',
      '/office/unknown',
    ]) {
      expect(officeReturnPath(destination)).toBeNull()
    }
    expect(isSafeCallback('/projects/example?panel=work')).toBe(true)
    expect(isSafeCallback('/office/../projects')).toBe(false)
  })
})
