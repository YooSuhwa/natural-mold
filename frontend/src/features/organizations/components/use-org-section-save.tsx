'use client'

import { useRef, useState } from 'react'
import { useIsMutating, useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { useUpdateOrganization } from '@/lib/hooks/use-organizations'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { useRegisterUnsavedOrgDraft } from '@/lib/org-scope/unsaved-drafts'
import { ApiError } from '@/lib/api/errors'
import type { OrganizationView, OrganizationPatch } from '@/lib/types/organization'
import { useOrgErrorMessage } from '../lib/error-message'

interface Review {
  version: string
  data: OrganizationPatch
  summary: string
  conflict: boolean
}
export function useOrgSectionSave(
  view: OrganizationView,
  canEdit: boolean,
  dirty: boolean,
  clear: () => void,
  success: string,
) {
  const client = useQueryClient()
  const update = useUpdateOrganization(view.id)
  const t = useTranslations('orgAdmin.settings.review')
  const message = useOrgErrorMessage()
  const [error, setError] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [question, setQuestion] = useState<Review | null>(null)
  const submitted = useRef(false)
  const scope = { mutationKey: organizationQueryKeys.orgAll(view.id) }
  const busy = useIsMutating(scope) > 0 || update.isPending
  useRegisterUnsavedOrgDraft(canEdit && dirty)
  function apply(request: Review) {
    setQuestion(null)
    if (!canEdit || !dirty || submitted.current || client.isMutating(scope)) return
    const current = client.getQueryData<OrganizationView>(organizationQueryKeys.org(view.id))
    if (
      current?.id !== view.id ||
      current.updated_at !== request.version ||
      (current.permissions && !current.permissions.includes('can_manage_policy'))
    ) {
      setStale(true)
      setError(t('changed'))
      return
    }
    submitted.current = true
    setError(null)
    update.mutate(
      { data: request.data, version: request.version },
      {
        onSuccess: () => {
          clear()
          setStale(false)
          toast.success(success)
        },
        onError: (err) => {
          setStale(err instanceof ApiError && err.code === 'stale_version')
          setError(message(err))
        },
        onSettled: () => {
          submitted.current = false
        },
      },
    )
  }
  function submit(data: OrganizationPatch, summary: string, conflict: boolean, confirm = false) {
    if (!dirty || busy || !canEdit) return
    const request = { version: view.updated_at, data, summary, conflict: conflict || stale }
    if (confirm || request.conflict) setQuestion(request)
    else apply(request)
  }
  const review = canEdit && question && (
    <DeleteConfirmDialog
      open
      destructive={false}
      title={t(question.conflict ? 'conflict' : 'title')}
      description={question.summary}
      confirmLabel={t(question.conflict ? 'overwrite' : 'apply')}
      onOpenChange={(open) => {
        if (!open) setQuestion(null)
      }}
      onConfirm={() => apply(question)}
      isPending={busy}
    />
  )
  return { submit, busy, error, review, stale }
}
