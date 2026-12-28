'use client'

import { useTranslations } from 'next-intl'

interface Props {
  account_label?: string
  destination?: string
  approval_reason?: string
}

export function ApprovalTargetDetails({ account_label, destination, approval_reason }: Props) {
  const t = useTranslations('chat.approval')
  const reasons: Record<string, string> = {
    arguments_changed: t('changedArguments'),
    definition_changed: t('changedDefinition'),
    destination_changed: t('changedDestination'),
    account_changed: t('changedAccount'),
    tier_changed: t('changedTier'),
    approval_required: t('approvalNowRequired'),
  }
  const reason =
    approval_reason && Object.hasOwn(reasons, approval_reason) ? reasons[approval_reason] : null
  if (!reason && !account_label && !destination) return null
  return (
    <div className="space-y-1.5 text-sm">
      {reason && (
        <p role="status" className="font-medium">
          {reason}
        </p>
      )}
      <dl className="grid gap-x-3 gap-y-1 sm:grid-cols-3">
        {account_label && (
          <>
            <dt className="text-muted-foreground">{t('executionAccount')}</dt>
            <dd className="min-w-0 wrap-anywhere sm:col-span-2">
              <bdi>{account_label}</bdi>
            </dd>
          </>
        )}
        {destination && (
          <>
            <dt className="text-muted-foreground">{t('targetAddress')}</dt>
            <dd className="min-w-0 wrap-anywhere sm:col-span-2">
              <bdi>{destination}</bdi>
            </dd>
          </>
        )}
      </dl>
    </div>
  )
}
