import { it, expect } from 'vitest'
import { formatSessionTime, formatRelative, formatRelativeShort } from './format-relative-time'
const now = new Date('2026-06-10T03:00:00Z')
it('keeps short timestamps and exposes the full date in both languages', () => {
  expect(formatSessionTime('2026-06-10T02:55:00Z', 'ko', now).short).toBe('5분')
  expect(formatSessionTime('2026-06-10T02:00:00Z', 'en', now).short).toBe('1h')
  expect(formatSessionTime('2026-06-09T02:00:00Z', 'en', now).long).toContain('2026')
  expect(formatSessionTime('invalid', 'ko', now).short).toBe('-')
})
it('uses the selected language in the same time zone', () => {
  expect(formatRelativeShort('2026-06-10T02:00:00', 'Yesterday', now, 'en')).toMatch(/11:00 AM/)
  expect(formatRelative('2026-06-10T02:00:00Z', 'en', now)).toBe('1 hour ago')
  expect(formatRelative('2026-06-10T02:00:00Z', 'ko', now)).toBe('1시간 전')
  expect(formatRelative('invalid', 'ko', now)).toBe('-')
})
