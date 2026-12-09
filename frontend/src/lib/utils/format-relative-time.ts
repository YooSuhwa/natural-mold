const TIMEZONE = 'Asia/Seoul'
const LOCALE = 'ko-KR'

const dayKeyFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: TIMEZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

const todayTimeFmt = new Intl.DateTimeFormat(LOCALE, {
  timeZone: TIMEZONE,
  hour: 'numeric',
  minute: '2-digit',
})

const monthDayFmt = new Intl.DateTimeFormat(LOCALE, {
  timeZone: TIMEZONE,
  month: 'numeric',
  day: 'numeric',
})

const longDateFmt = new Intl.DateTimeFormat(LOCALE, {
  timeZone: TIMEZONE,
  year: 'numeric',
  month: 'long',
  day: 'numeric',
})

const mediumDateFmt = new Intl.DateTimeFormat(LOCALE, {
  timeZone: TIMEZONE,
  year: 'numeric',
  month: 'short',
  day: 'numeric',
})

function dayKey(d: Date): string {
  return dayKeyFmt.format(d)
}

export function parseTimestamp(value: Date | string): Date {
  if (value instanceof Date) return value
  const hasTz = /Z|[+-]\d{2}:?\d{2}$/.test(value)
  return new Date(hasTz ? value : value + 'Z')
}

export function formatRelativeShort(
  date: Date | string,
  yesterdayLabel: string,
  now: Date = new Date(),
): string {
  const d = parseTimestamp(date)
  const dKey = dayKey(d)
  const nowKey = dayKey(now)

  if (dKey === nowKey) {
    return todayTimeFmt.format(d)
  }

  const yesterday = new Date(now.getTime() - 86_400_000)
  if (dKey === dayKey(yesterday)) {
    return yesterdayLabel
  }

  return monthDayFmt.format(d)
}

export function formatLongDate(date: Date | string): string {
  return longDateFmt.format(parseTimestamp(date))
}

export function formatMediumDate(date: Date | string): string {
  return mediumDateFmt.format(parseTimestamp(date))
}

const shortMonthDayFmt = new Intl.DateTimeFormat(LOCALE, {
  timeZone: TIMEZONE,
  month: 'short',
  day: 'numeric',
})

const relativeFmt = new Intl.RelativeTimeFormat(LOCALE, {
  numeric: 'auto',
})

export function formatRelativeKo(date: Date | string, now: Date = new Date()): string {
  const d = parseTimestamp(date)
  const diffSec = Math.max(0, (now.getTime() - d.getTime()) / 1000)
  if (diffSec < 60) return relativeFmt.format(0, 'second')
  if (diffSec < 3600) return relativeFmt.format(-Math.floor(diffSec / 60), 'minute')
  if (diffSec < 86_400) return relativeFmt.format(-Math.floor(diffSec / 3600), 'hour')
  if (diffSec < 86_400 * 7) return relativeFmt.format(-Math.floor(diffSec / 86_400), 'day')
  return shortMonthDayFmt.format(d)
}
