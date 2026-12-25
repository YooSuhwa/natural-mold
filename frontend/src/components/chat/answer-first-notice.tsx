import { useAuiState } from '@assistant-ui/react'
import { useAgUiInterrupts } from '@assistant-ui/react-ag-ui'
import { useTranslations } from 'next-intl'
import { isReadOnlyAgUiInterrupt } from '@/lib/ag-ui/chat-actions-interrupts'

export function AnswerFirstNotice() {
  const t = useTranslations('chat.input')
  const pending = useAgUiInterrupts()
  const hasDraft = useAuiState((state) => !state.thread.isRunning && !state.composer.isEmpty)
  if (!pending.length || !hasDraft) return null
  return (
    <p role="status" className="px-3.5 pt-2.5 text-sm text-muted-foreground">
      {t(pending.some(isReadOnlyAgUiInterrupt) ? 'waitForRequest' : 'answerFirst')}
    </p>
  )
}
