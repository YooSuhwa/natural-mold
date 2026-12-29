'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { isStaleVersionError } from '@/lib/hooks/use-organizations'
import { Input } from '@/components/ui/input'

interface CredentialExpiryFieldProps {
  value: string
  onChange: (value: string) => void
  disabled?: boolean
}

export function CredentialExpiryField({ value, onChange, disabled }: CredentialExpiryFieldProps) {
  const t = useTranslations('credentials.expiry')
  const id = useId()
  return (
    <div className="space-y-1.5">
      <label className="text-sm font-medium" htmlFor={id}>
        {t('label')}
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          id={id}
          className="max-w-48"
          type="date"
          max="9999-12-31"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          aria-describedby={id + '-help'}
          disabled={disabled}
        />
        {value ? (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => onChange('')}
            disabled={disabled}
          >
            {t('clear')}
          </Button>
        ) : null}
      </div>
      <p id={id + '-help'} className="text-xs text-muted-foreground">
        {t('help')}
      </p>
    </div>
  )
}

interface CredentialExpiryEditorProps {
  expiresOn?: string | null
  save?: (date: string | null) => Promise<unknown>
}

export function CredentialExpiryEditor({ expiresOn, save }: CredentialExpiryEditorProps) {
  const t = useTranslations('credentials.expiry')
  const [value, setValue] = useState(expiresOn ?? '')
  const [pending, setPending] = useState(false)
  const credentialCopy = useTranslations('credentials')
  if (!save) {
    return (
      <p className="text-xs text-muted-foreground">
        {t('label')} · {expiresOn || t('none')}
      </p>
    )
  }

  async function submit() {
    if (!save || pending) return
    setPending(true)
    try {
      await save(value || null)
      toast.success(t('saved'))
    } catch (error) {
      toast.error(isStaleVersionError(error) ? credentialCopy('staleVersion') : t('failed'))
    } finally {
      setPending(false)
    }
  }

  return (
    <div className="space-y-2">
      <CredentialExpiryField value={value} onChange={setValue} disabled={pending} />
      {value !== (expiresOn ?? '') ? (
        <Button type="button" size="sm" variant="outline" onClick={submit} disabled={pending}>
          {t('save')}
        </Button>
      ) : null}
    </div>
  )
}
