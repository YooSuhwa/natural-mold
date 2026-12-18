'use client'

import { useFormatter, useTranslations } from 'next-intl'
import { z } from 'zod'

const money = z.string().regex(/^\d{1,12}\.\d{8}$/)
const text = z.string().refine((value) => value.trim().length > 0)
const names = z.array(text).max(8)
const schema = z.object({
  action_index: z.number().int().nonnegative(),
  provider: text,
  model: text,
  items: z
    .array(
      z.object({
        summary: text,
        max: money,
        reference_files: names.optional(),
      }),
    )
    .min(1)
    .max(2),
  currency: z.literal('USD'),
  max_total: money,
  expires_at: z.string().datetime({ offset: true }),
  reference_files: names,
  allow_session: z.literal(false),
})

const units = (value: string) => BigInt(value.replace('.', ''))
const amount = (value: string) => value.replace(/0+$/, '').replace(/\.$/, '')

export function validCostChoices(allowed?: readonly string[]) {
  return allowed?.length === 2 && allowed.includes('approve') && allowed.includes('reject')
}

export function readCost(raw: unknown, index?: number) {
  const parsed = schema.safeParse(raw)
  if (!parsed.success) return null
  const data = parsed.data
  const listed = data.items.flatMap((item) => item.reference_files ?? [])
  if (
    data.items.some((item) => item.reference_files !== undefined) &&
    (listed.length !== data.reference_files.length ||
      listed.some((name, i) => data.reference_files[i] !== name))
  )
    return null
  if (
    data.action_index !== index ||
    !data.items.every((i) => units(i.max) > BigInt(0)) ||
    data.items.reduce((n, item) => n + units(item.max), BigInt(0)) !== units(data.max_total)
  )
    return null
  return data
}

export function ImageConsent({ cost }: { cost: ReturnType<typeof readCost> }) {
  const t = useTranslations('chat.approval')
  const format = useFormatter()
  if (!cost) return <p role="alert">{t('priceMissing')}</p>
  return (
    <div className="space-y-2 text-sm wrap-anywhere">
      <p className="break-keep">
        {t('imageCost', {
          count: cost.items.length,
          provider: cost.provider,
          model: cost.model,
          amount: amount(cost.max_total),
        })}
      </p>
      <ol className="list-decimal pl-5">
        {cost.items.map((item, index) => (
          <li key={index}>
            {item.summary} · {amount(item.max)} {cost.currency}
            {item.reference_files?.length ? (
              <p>{t('imageRefs', { names: item.reference_files.join(', ') })}</p>
            ) : null}
          </li>
        ))}
      </ol>
      {cost.reference_files.length && !cost.items.some((item) => item.reference_files?.length) ? (
        <p>{t('imageRefs', { names: cost.reference_files.join(', ') })}</p>
      ) : null}
      <p className="text-xs text-muted-foreground">
        {t('imageExpiry', {
          expiry: format.dateTime(new Date(cost.expires_at), {
            year: 'numeric',
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
            timeZoneName: 'short',
          }),
        })}
      </p>
    </div>
  )
}
