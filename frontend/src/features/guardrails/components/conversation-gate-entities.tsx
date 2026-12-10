import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import type { ConversationGateEntityAction } from '@/lib/types/guardrails'

const SELECT_CLASS = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm'

export function ConversationGateEntities({
  supported,
  actions,
  prohibitOriginal,
  disabled,
  onChange,
}: {
  supported: string[]
  actions: Record<string, ConversationGateEntityAction>
  prohibitOriginal: boolean
  disabled: boolean
  onChange: (actions: Record<string, ConversationGateEntityAction>) => void
}) {
  const t = useTranslations('guardrails.conversationGate')
  const [entity, setEntity] = useState(supported.includes('PERSON') ? 'PERSON' : supported[0])
  const entityLabel = (code: string) => (t.has(`entity.${code}`) ? t(`entity.${code}`) : code)
  const configured = supported.filter((code) => actions[code])
  return (
    <div className="space-y-2">
      <h4 className="moldy-ui-label">{t('entityActions')}</h4>
      <p className="moldy-ui-caption text-muted-foreground">{t('entityHint')}</p>
      {supported.length > 0 && !disabled && (
        <div className="grid gap-3 sm:grid-cols-2">
          <FormFieldShell id="gate-entity" label={t('entitySelect')}>
            <select
              id="gate-entity"
              className={SELECT_CLASS}
              value={entity}
              onChange={(event) => setEntity(event.target.value)}
            >
              {supported.map((code) => (
                <option key={code} value={code}>
                  {entityLabel(code)}
                </option>
              ))}
            </select>
          </FormFieldShell>
          <FormFieldShell id="gate-entity-action" label={t('entityAction')}>
            <select
              id="gate-entity-action"
              className={SELECT_CLASS}
              value={actions[entity] ?? 'inherit'}
              onChange={(event) => {
                const action = event.target.value
                const next = { ...actions }
                if (action === 'inherit') delete next[entity]
                else if (action === 'observe' || action === 'redact' || action === 'block')
                  next[entity] = action
                onChange(next)
              }}
            >
              <option value="inherit">{t('inherit')}</option>
              <option value="observe" disabled={prohibitOriginal}>
                {t('observeEntity')}
              </option>
              <option value="redact">{t('action.redact')}</option>
              <option value="block">{t('action.block')}</option>
            </select>
          </FormFieldShell>
        </div>
      )}
      {configured.length > 0 ? (
        <ul aria-label={t('entityActions')} className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
          {configured.map((code) => (
            <li key={code}>
              {entityLabel(code)} ·{' '}
              {actions[code] === 'observe' ? t('observeEntity') : t(`action.${actions[code]}`)}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">{t('noOverrides')}</p>
      )}
    </div>
  )
}
