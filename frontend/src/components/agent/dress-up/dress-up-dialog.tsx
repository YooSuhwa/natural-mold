'use client'
import dressUp from './dress-up.module.css'

import { useCallback, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import type { Appearance } from '@moldy/moldy-character/appearance'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { DialogShell } from '@/components/shared/dialog-shell'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import { Studio, type DressUpWords } from './studio'

export interface DressUpDialogProps {
  at: DressUpPart | null
  onClose: () => void
  finalFocus?: () => HTMLElement | true
  agentId: string
  look: Appearance
  basic: Appearance
  words: DressUpWords & { closeTitle: string; closeDescription: string }
  saveUnchanged?: boolean
  photoFollows?: boolean
  onSave: (look: Appearance, cheer: () => Promise<void>) => Promise<string | null>
}

export function DressUpDialog({
  at,
  onClose,
  finalFocus,
  agentId,
  look,
  basic,
  words,
  saveUnchanged = false,
  photoFollows = true,
  onSave,
}: DressUpDialogProps) {
  const t = useTranslations('agent.dressUp')
  const [start, setStart] = useState<DressUpPart>('shape')
  if (at && at !== start) setStart(at)
  const [asking, setAsking] = useState(false)
  const draft = useRef({ changed: false, saving: false })
  const firstTab = useRef<HTMLButtonElement>(null)
  const keepDraft = useCallback((state: { changed: boolean; saving: boolean }) => {
    draft.current = state
  }, [])

  function close() {
    if (draft.current.saving) return
    if (draft.current.changed) setAsking(true)
    else onClose()
  }

  return (
    <DialogShell
      open={at !== null}
      onOpenChange={(next) => {
        if (!next) close()
      }}
      size="console"
      height="tall"
      className={dressUp.shell}
      initialFocus={firstTab}
      finalFocus={finalFocus}
    >
      <Studio
        agentId={agentId}
        look={look}
        basic={basic}
        words={words}
        start={start}
        saveUnchanged={saveUnchanged}
        photoFollows={photoFollows}
        firstTab={firstTab}
        onDraft={keepDraft}
        onSave={onSave}
        onCancel={close}
        onSaved={onClose}
      />
      <DeleteConfirmDialog
        destructive={false}
        open={asking}
        onOpenChange={setAsking}
        title={words.closeTitle}
        description={words.closeDescription}
        cancelLabel={t('close.keep')}
        confirmLabel={t('close.discard')}
        onConfirm={() => {
          setAsking(false)
          onClose()
        }}
      />
    </DialogShell>
  )
}
