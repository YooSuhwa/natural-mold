import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/shared/empty-state'
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectItem,
  SelectContent,
} from '@/components/ui/select'
import type { ReactNode } from 'react'

export function Choice({
  label,
  value,
  items,
  onChange,
}: {
  label: string
  value: string
  items: readonly (readonly [string, string])[]
  onChange: (value: string) => void
}) {
  return (
    <Select
      value={value}
      onValueChange={(next) => {
        if (next !== null) onChange(next)
      }}
    >
      <SelectTrigger aria-label={label} className="min-h-11 max-w-full border-input">
        <SelectValue>{items.find(([id]) => id === value)?.[1]}</SelectValue>
      </SelectTrigger>
      <SelectContent>
        {items.map(([id, name]) => (
          <SelectItem key={id} value={id} className="min-h-11">
            {name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
export function LoadError({
  status,
  retry,
  reset,
}: {
  status: number
  retry: () => void
  reset: () => void
}) {
  const t = useTranslations('dashboard.analytics')
  const denied = [401, 403, 404].includes(status)
  const shouldReset = [409, 422].includes(status)
  return (
    <div role="alert">
      <EmptyState
        kind={denied ? 'forbidden' : 'no-results'}
        title={t(
          status === 401
            ? 'login'
            : denied
              ? 'denied'
              : status === 409
                ? 'expired'
                : status === 422
                  ? 'invalid'
                  : 'failedLoad',
        )}
        action={
          <Button variant="outline" onClick={shouldReset ? reset : retry}>
            {t(shouldReset ? 'reset' : 'retry')}
          </Button>
        }
      />
    </div>
  )
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="min-w-0 space-y-4 rounded-lg border bg-card p-4 md:p-5">
      <h2 className="text-body font-semibold">{title}</h2>
      {children}
    </section>
  )
}
export function Stat({
  label,
  value,
  hint,
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
}) {
  return (
    <div className="min-w-0 space-y-1 break-words rounded-lg border bg-card p-4">
      <div className="text-caption font-medium text-muted-foreground">{label}</div>
      <div className="text-heading font-semibold tabular-nums">{value}</div>
      {hint && <div className="text-caption text-muted-foreground">{hint}</div>}
    </div>
  )
}
