'use client'

import type { ReactNode } from 'react'
import { useAui, useAuiState } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { PartialModelOutput } from '@/lib/chat/partial-model-output'

export function PartialStreamRecovery({
  output,
  retry,
}: {
  readonly output: PartialModelOutput
  readonly retry?: ReactNode
}) {
  const t = useTranslations('chat.message.partialStream')
  const aui = useAui()
  const draftUnavailable = useAuiState(
    (s) =>
      s.thread.isRunning || Boolean(s.thread.composer.text || s.thread.composer.attachments.length),
  )
  const tools = output.tools.map(({ name, state }) => t('tool', { name, state: t(state) }))
  if (!output.text && tools.length === 0) return null

  const prepareDraft = () => {
    const composer = aui.thread.composer()
    const draft = composer.getState()
    if (aui.thread.getState().isRunning || draft.text || draft.attachments.length) return
    const evidence = [output.text, ...tools, output.truncated ? t('truncated') : '']
      .filter(Boolean)
      .join('\n')
      .split('\n')
      .map((line) => `> ${line}`)
      .join('\n')
    composer.setText(`${t('instruction')}\n\n${evidence}`)
  }

  return (
    <div className="space-y-2">
      <p className="font-medium">{t('record')}</p>
      {output.text && <p className="whitespace-pre-wrap break-words">{output.text}</p>}
      {tools.length > 0 && (
        <ul className="list-inside list-disc">
          {tools.map((tool, index) => (
            <li key={index}>{tool}</li>
          ))}
        </ul>
      )}
      {output.truncated && <p className="text-muted-foreground">{t('truncated')}</p>}
      {retry && !draftUnavailable && <p className="text-muted-foreground">{t('retryHint')}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={draftUnavailable}
          onClick={prepareDraft}
        >
          {t('continue')}
        </Button>
        {!draftUnavailable && retry}
      </div>
    </div>
  )
}
