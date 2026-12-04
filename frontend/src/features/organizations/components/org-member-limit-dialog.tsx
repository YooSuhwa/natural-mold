'use client'

import { useTranslations } from 'next-intl'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Skeleton } from '@/components/ui/skeleton'
import { useOrgUserLimit, useSaveUserLimit } from '@/lib/hooks/use-org-governance'
import type { MemberView } from '@/lib/types/organization'

import { MemberBudgetForm } from './member-budget-form'
import { usd } from '../lib/amount'

interface MemberLimitDialogProps {
  orgId: string
  member: MemberView
  onClose: () => void
}

/** S10 "월 한도 지정": the member's monthly limit in this organization (empty = org default). */
export function MemberLimitDialog({ orgId, member, onClose }: MemberLimitDialogProps) {
  const t = useTranslations('orgAdmin.members.limit')
  const save = useSaveUserLimit(orgId)
  const limit = useOrgUserLimit(orgId, member.user_id)
  return (
    <DialogShell
      open
      onOpenChange={(open) => (open ? undefined : onClose())}
      size="sm"
      height="compact"
    >
      <DialogShell.Header
        title={t('title', { name: member.display_name })}
        description={t('description')}
      />
      {limit.isPending ? (
        <DialogShell.Body>
          <Skeleton className="h-16 w-full" />
        </DialogShell.Body>
      ) : limit.data ? (
        <DialogShell.Body>
          <div className="space-y-4">
            <p className="text-sm">
              {t('usage', {
                used: usd(limit.data.used, true) ?? '',
                limit: usd(limit.data.effective_limit, true) ?? t('noLimit'),
              })}
            </p>
            <MemberBudgetForm
              key={member.user_id}
              view={limit.data}
              editable
              pending={save.isPending}
              refresh={limit.refetch}
              onSaved={onClose}
              onCancel={onClose}
              save={(changes, version) =>
                save.mutateAsync({ userId: member.user_id, limit: changes, version })
              }
            />
          </div>
        </DialogShell.Body>
      ) : (
        <DialogShell.Body>
          <ApiErrorState error={limit.error} onRetry={() => void limit.refetch()} />
        </DialogShell.Body>
      )}
    </DialogShell>
  )
}
