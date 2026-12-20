'use client'

import { useLayoutEffect } from 'react'
import { useAui, useAuiState } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { Textarea } from '@/components/ui/textarea'
import type { MainBinding } from '@/lib/ag-ui/main-conversation'

export function useHandoverDraft(binding: MainBinding | null) {
  const aui = useAui()
  useLayoutEffect(() => {
    if (!binding?.handoverDraft) return
    const { handoverDraft, executionId, main, handoverRequired } = binding
    const saved = handoverDraft.take()
    if (
      saved &&
      saved.main.main_conversation_id === main.main_conversation_id &&
      saved.main.main_generation === main.main_generation &&
      ((saved.executionId === executionId &&
        saved.main.context_revision === main.context_revision &&
        saved.main.checkpoint_id === main.checkpoint_id) ||
        (saved.executionId !== executionId &&
          main.checkpoint_id === null &&
          saved.main.context_revision + 1 === main.context_revision)) &&
      aui.composer.getState().isEmpty
    ) {
      aui.composer.setText(saved.text)
    }
    if (handoverRequired)
      handoverDraft.save({ executionId, main, text: aui.composer.getState().text })
  }, [aui, binding])
}

export function HandoverInput({ binding }: { binding: MainBinding }) {
  const t = useTranslations('moldyHome')
  const aui = useAui()
  const value = useAuiState((state) => state.composer.text)
  return (
    <Textarea
      aria-label={t('handoverDraft')}
      placeholder={t('handoverDraft')}
      value={value}
      onChange={(event) => {
        const text = event.currentTarget.value
        aui.composer.setText(text)
        binding.handoverDraft?.save({
          executionId: binding.executionId,
          main: binding.main,
          text,
        })
      }}
    />
  )
}
