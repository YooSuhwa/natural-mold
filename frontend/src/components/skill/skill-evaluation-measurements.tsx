import { useTranslations } from 'next-intl'

import type { JsonObject, JsonValue } from '@/lib/types/json'

function interval(value: JsonValue | undefined) {
  if (!Array.isArray(value) || value.length !== 2) return null
  const [low, high] = value
  if (typeof low !== 'number' || typeof high !== 'number' || low > high) return null
  return [low, high].map((n) => (n * 100).toFixed(1).replace('-', '−'))
}

export function ComparisonIntervals({ benchmark }: { readonly benchmark: JsonObject }) {
  const t = useTranslations('skill.intake')
  const lift = interval(benchmark.interval)
  const [withSkill, withoutSkill] = Array.isArray(benchmark.wilson)
    ? benchmark.wilson.map(interval)
    : []
  return (
    <>
      {typeof benchmark.lift !== 'number' &&
        typeof benchmark.valid === 'number' &&
        typeof benchmark.requested === 'number' &&
        benchmark.requested > 0 && (
          <p>{t('pairs', { valid: benchmark.valid, total: benchmark.requested })}</p>
        )}
      {lift && <p>{t('liftInterval', { low: lift[0], high: lift[1] })}</p>}
      {withSkill && withoutSkill && (
        <p>
          {t('firstIntervals', {
            withLow: withSkill[0],
            withHigh: withSkill[1],
            withoutLow: withoutSkill[0],
            withoutHigh: withoutSkill[1],
          })}
        </p>
      )}
    </>
  )
}

export function AnswerChecks({ result }: { readonly result: JsonObject }) {
  const t = useTranslations('skill.intake')
  return (['with_skill_checks', 'without_skill_checks'] as const).map((key) => {
    const attempts = result[key]
    if (!Array.isArray(attempts)) return null
    return attempts.map((checks, attempt) => {
      if (!Array.isArray(checks) || !checks.length) return null
      const heading = t(key === 'with_skill_checks' ? 'checksWith' : 'checksWithout', {
        repeat: attempt + 1,
      })
      const outcomes = checks.map((value, i) =>
        t(value === true ? 'checkPass' : value === false ? 'checkFail' : 'checkUnknown', {
          index: i + 1,
        }),
      )
      return (
        <p key={heading} className="mt-2 text-body">
          {[heading, ...outcomes].join(' · ')}
        </p>
      )
    })
  })
}
