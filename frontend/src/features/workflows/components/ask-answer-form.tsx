'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

export function AskAnswerForm({
  onAnswer,
  busy,
}: {
  onAnswer: (text: string) => void
  busy: boolean
}) {
  const t = useTranslations('workflows.ask')
  const [answer, setAnswer] = useState('')
  const text = answer.trim()
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        if (text && !busy) onAnswer(text)
      }}
    >
      <Textarea
        rows={3}
        maxLength={2000}
        value={answer}
        disabled={busy}
        aria-label={t('answer')}
        placeholder={t('placeholder')}
        onChange={(event) => setAnswer(event.target.value)}
      />
      <Button type="submit" size="sm" className="self-start" disabled={!text || busy}>
        {t('send')}
      </Button>
    </form>
  )
}
