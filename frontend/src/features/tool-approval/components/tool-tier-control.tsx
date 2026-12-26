import { useState } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import type { ToolTier, ToolTierUpdate } from '@/lib/types/guardrails'
import { SELECT_CLASS } from './tool-approval-settings'

export function ToolTierControl({
  target,
  admin = false,
  busy,
  onSave,
}: {
  target: ToolTier
  admin?: boolean
  busy: boolean
  onSave?: (change: ToolTierUpdate) => void
}) {
  const t = useTranslations('guardrails.toolPolicies')
  const { base_tier: base, effective_tier: current, tool_fingerprint: fingerprint } = target
  const initial = (admin ? target.risk_tier : current) ?? null
  const [tier, setTier] = useState(initial)
  const [confirmed, setConfirmed] = useState(false)
  if (base == null || current == null) return null
  const lower = (tier ?? base) < current
  const editable = target.tier_editable && onSave && fingerprint && (admin || current < 3)
  return (
    <div className="space-y-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-muted-foreground">
          {t('tierSummary', { base, effective: current })}
        </span>
        {editable ? (
          <>
            <select
              aria-label={t('tierField')}
              className={SELECT_CLASS}
              value={tier ?? 'default'}
              disabled={busy}
              onChange={(event) => {
                setConfirmed(false)
                setTier(event.target.value === 'default' ? null : Number(event.target.value))
              }}
            >
              {admin ? <option value="default">{t('tierDefault')}</option> : null}
              {[0, 1, 2, 3]
                .filter((n) => admin || n >= current)
                .map((n) => (
                  <option key={n} value={n}>
                    {t('tierOption', { tier: n })}
                  </option>
                ))}
            </select>
            <Button
              size="sm"
              variant="outline"
              disabled={busy || (tier === initial && !lower) || (lower && !confirmed)}
              onClick={() => onSave({ risk_tier: tier, tool_fingerprint: fingerprint })}
            >
              {t(admin ? 'tierSave' : 'tierRaise')}
            </Button>
          </>
        ) : null}
      </div>
      {editable && lower ? (
        <label className="moldy-status-warn flex items-center gap-2 rounded-md p-2">
          <Checkbox
            checked={confirmed}
            disabled={busy}
            onCheckedChange={(checked) => setConfirmed(checked === true)}
          />
          {t('lowerConfirm')}
        </label>
      ) : null}
    </div>
  )
}
