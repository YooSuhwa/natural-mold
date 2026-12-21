'use client'

import { createContext, useContext, type ReactNode } from 'react'
import type { MainContext } from './moldy-agent-input'

type HandoverDraft = {
  readonly executionId: string
  readonly main: MainContext
  readonly text: string
}

export function createHandoverDraft() {
  let saved: HandoverDraft | null = null
  return {
    save(draft: HandoverDraft) {
      saved = draft
    },
    take(): HandoverDraft | null {
      const draft = saved
      saved = null
      return draft
    },
  }
}

export type MainBinding = {
  readonly accessRevision?: string
  readonly readOnlyAccess?: boolean
  readonly blockSubmission?: boolean
  readonly modelChangePending?: boolean
  readonly composerControls?: ReactNode
  readonly onAccessConflict?: (errorCode: string, text?: string) => void
  readonly model?: { readonly display_name: string; readonly context_window?: number | null }
  readonly executionId: string
  readonly main: MainContext
  readonly onMainConflict?: (text: string) => void
  readonly recoveredDraft?: { readonly text: string; readonly clear: () => void }
  readonly handoverRequired?: boolean
  readonly handoverDraft?: ReturnType<typeof createHandoverDraft>
  readonly inlineChoices?: boolean
  readonly actions: readonly string[]
  readonly refresh: () => Promise<unknown>
}

export const MainConversation = createContext<MainBinding | null>(null)

export function useMainBinding(id: string) {
  const current = useContext(MainConversation)
  return current?.executionId === id ? current : null
}
