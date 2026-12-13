const TIMEZONE = 'Asia/Seoul'
const LOCALE = 'ko-KR'

const dayKeyFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: TIMEZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

function localFormat(locale: string, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat(locale, { timeZone: TIMEZONE, ...options })
}

function dayKey(d: Date): string {
  return dayKeyFmt.format(d)
}

export function parseTimestamp(value: Date | string): Date {
  if (value instanceof Date) return value
  const hasTz = /Z|[+-]\d{2}:?\d{2}$/.test(value)
  return new Date(hasTz ? value : value + 'Z')
}

export function formatSessionTime(value: string, locale: string, now = new Date()) {
  const date = parseTimestamp(value)
  if (!Number.isFinite(date.getTime())) return { short: '-', long: '-' }
  const long = localFormat(locale, { dateStyle: 'long', timeStyle: 'short' }).format(date)
  const min = Math.max(0, Math.floor((now.getTime() - date.getTime()) / 60000))
  const unit = (value: number, unit: string) =>
    new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'narrow' }).format(value)
  const short =
    min < 1
      ? new Intl.RelativeTimeFormat(locale, { numeric: 'auto' }).format(0, 'second')
      : min < 60
        ? unit(min, 'minute')
        : min < 1440
          ? unit(Math.floor(min / 60), 'hour')
          : min < 10080
            ? unit(Math.floor(min / 1440), 'day')
            : localFormat(locale, { month: 'numeric', day: 'numeric' }).format(date)
  return { short, long }
}

export function formatRelativeShort(
  date: Date | string,
  yesterdayLabel: string,
  now: Date = new Date(),
  locale: string = LOCALE,
): string {
  const d = parseTimestamp(date)
  if (!Number.isFinite(d.getTime())) return '-'
  const dKey = dayKey(d)
  const nowKey = dayKey(now)

  if (dKey === nowKey) {
    return localFormat(locale, { hour: 'numeric', minute: '2-digit' }).format(d)
  }

  const yesterday = new Date(now.getTime() - 86_400_000)
  if (dKey === dayKey(yesterday)) {
    return yesterdayLabel
  }

  return localFormat(locale, { month: 'numeric', day: 'numeric' }).format(d)
}

export function formatLongDate(date: Date | string, locale = LOCALE): string {
  return localFormat(locale, { year: 'numeric', month: 'long', day: 'numeric' }).format(
    parseTimestamp(date),
  )
}
export function formatMediumDate(date: Date | string, locale = LOCALE): string {
  return localFormat(locale, { year: 'numeric', month: 'short', day: 'numeric' }).format(
    parseTimestamp(date),
  )
}

export function formatRelative(date: Date | string, locale = 'ko', now: Date = new Date()): string {
  const d = parseTimestamp(date)
  if (!Number.isFinite(d.getTime())) return '-'
  const relativeFmt = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' })
  const diffSec = Math.max(0, (now.getTime() - d.getTime()) / 1000)
  if (diffSec < 60) return relativeFmt.format(0, 'second')
  if (diffSec < 3600) return relativeFmt.format(-Math.floor(diffSec / 60), 'minute')
  if (diffSec < 86_400) return relativeFmt.format(-Math.floor(diffSec / 3600), 'hour')
  if (diffSec < 86_400 * 7) return relativeFmt.format(-Math.floor(diffSec / 86_400), 'day')
  return localFormat(locale, { month: 'short', day: 'numeric' }).format(d)
}
