'use client'

import { useEffect, useRef } from 'react'
import { useAui, useAuiState } from '@assistant-ui/react'
import type { DocumentNote } from '@/lib/chat/context/document-annotations'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import { useRegisterUnsavedOrgDraft } from '@/lib/org-scope/unsaved-drafts'
import { useSideChat } from './side-chat-context'

export function useSideChatDraft(
  conversationId: string | null,
  references: readonly ResourceContextReference[],
  notes: readonly DocumentNote[],
) {
  const aui = useAui()
  const workspace = useSideChat()
  const draft = workspace?.draft
  const isSide = Boolean(conversationId && conversationId === workspace?.sideId)
  const hasUnsentText = useAuiState(
    (state) => state.composer.isEditing && state.composer.text.trim() !== '',
  )
  useRegisterUnsavedOrgDraft((isSide && hasUnsentText) || notes.length > 0)
  const latest = useRef({ references, notes })
  useEffect(() => {
    latest.current = { references, notes }
  }, [references, notes])
  useEffect(() => {
    if (!isSide || !draft) return
    if (draft.current) {
      aui.composer.setText(draft.current.text)
    }
    return () => {
      draft.current = {
        text: aui.composer.getState().text,
        references: latest.current.references,
        ...(latest.current.notes.length ? { notes: latest.current.notes } : {}),
      }
    }
  }, [aui, draft, isSide])
}
