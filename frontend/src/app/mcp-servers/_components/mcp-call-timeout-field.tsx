'use client'

import { useState, type FormEvent } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

const MAX_SECONDS = 300

interface Props {
  id: string
  value: number | null
  pending: boolean
  onSave: (value: number | null) => void
}

export function McpCallTimeoutField({ id, value, pending, onSave }: Props) {
  const t = useTranslations('mcp.detail.callTimeout')
  const tc = useTranslations('common')
  const [text, setText] = useState(value === null ? '' : String(value))
  const entered = text.trim()
  const seconds = entered === '' ? null : Number(entered)
  const invalid =
    seconds !== null && (!Number.isInteger(seconds) || seconds < 1 || seconds > MAX_SECONDS)

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    onSave(seconds)
  }

  return (
    <form className="space-y-1.5" onSubmit={handleSubmit}>
      <label className="text-xs font-medium" htmlFor={id}>
        {t('label')}
      </label>
      <div className="flex gap-2">
        <Input
          id={id}
          inputMode="numeric"
          value={text}
          placeholder={t('default')}
          aria-invalid={invalid}
          aria-describedby={`${id}-help`}
          onChange={(event) => setText(event.target.value)}
        />
        <Button
          type="submit"
          variant="outline"
          disabled={invalid || pending || seconds === value}
          aria-label={t('save')}
        >
          {tc('save')}
        </Button>
      </div>
      <p
        id={`${id}-help`}
        className={invalid ? 'text-xs text-destructive' : 'text-xs text-muted-foreground'}
      >
        {t(invalid ? 'invalid' : 'help', { max: MAX_SECONDS })}
      </p>
    </form>
  )
}
