'use client'

import { useId } from 'react'
import { useTranslations } from 'next-intl'
import { validField, type ReviewField } from '@/lib/display/tool-labels'
import { Input } from '@/components/ui/input'

interface SummaryProps {
  title: string
  description?: string
  fields: readonly ReviewField[]
  privateInput?: boolean
  edits?: Record<string, string>
  onChange?: (edits: Record<string, string>) => void
}

export function ApprovalSummary({
  title,
  description,
  fields,
  privateInput,
  edits,
  onChange,
}: SummaryProps) {
  const errorPrefix = useId()
  const t = useTranslations('chat.approval')
  return (
    <div className="min-w-0 space-y-2 wrap-anywhere">
      <p className="text-sm font-semibold">
        <bdi>{title}</bdi>
      </p>
      {description && <p className="text-sm text-muted-foreground">{description}</p>}
      {fields.length > 0 && (
        <dl className="grid gap-2">
          {fields.map((field, index) => {
            const errorId = `${errorPrefix}-${index}`
            const value = edits?.[field.field] ?? (privateInput ? '' : field.value)
            const invalid = (!privateInput || Boolean(value)) && !validField(field, value)
            return (
              <div className="grid min-w-0 gap-1" key={field.field}>
                <dt className="text-xs text-muted-foreground">{field.label}</dt>
                <dd className="text-sm">
                  {onChange && field.editable ? (
                    <>
                      <Input
                        autoComplete={privateInput ? 'off' : undefined}
                        spellCheck={privateInput ? false : undefined}
                        maxLength={privateInput ? 254 : undefined}
                        aria-label={field.label}
                        value={value}
                        aria-invalid={invalid}
                        aria-describedby={invalid ? errorId : undefined}
                        onChange={(event) =>
                          onChange({ ...edits, [field.field]: event.target.value })
                        }
                      />
                      {invalid && (
                        <span id={errorId} role="alert" className="text-xs text-destructive">
                          {t('invalidField')}
                        </span>
                      )}
                    </>
                  ) : (
                    field.value
                  )}
                </dd>
              </div>
            )
          })}
        </dl>
      )}
    </div>
  )
}
