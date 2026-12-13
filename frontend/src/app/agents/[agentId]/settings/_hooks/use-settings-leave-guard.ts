'use client'

import { useConfirmDialog } from '@/components/shared/confirm-dialog'
import { useEffect } from 'react'
import { useRouter } from 'next/navigation'
import { useTranslations } from 'next-intl'

import { useRegisterUnsavedOrgDraft } from '@/lib/org-scope/unsaved-drafts'

export function useSettingsLeaveGuard(agentId: string, isDirty: boolean) {
  const { ask, dialog } = useConfirmDialog(agentId)
  const router = useRouter()
  const t = useTranslations('agent.settings')

  useRegisterUnsavedOrgDraft(isDirty)

  useEffect(() => {
    if (!isDirty) return
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault()
    }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [isDirty])

  async function handleBack() {
    if (isDirty && !(await ask(t('unsavedWarning')))) return
    const hasAppHistory =
      typeof document !== 'undefined' &&
      document.referrer &&
      new URL(document.referrer).origin === window.location.origin
    if (hasAppHistory) {
      router.back()
    } else {
      router.push(`/agents/${agentId}`)
    }
  }
  return { handleBack, dialog }
}
