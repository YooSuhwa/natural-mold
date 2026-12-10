'use client'

import { useTranslations } from 'next-intl'
import { EmptyState } from '@/components/shared/empty-state'
import { CompanyAdminGate } from '@/features/company-settings/components/company-admin-gate'
import { AuditEventsContent } from '../../../_components/audit-events-content'

export function CompanyAuditContent() {
  const t = useTranslations('appSettings.audit')
  return (
    <CompanyAdminGate title={t('companyTitle')} description={t('companyDescription')}>
      {({ overview, tenantId }) =>
        overview.access === 'admin' || overview.access === 'auditor' ? (
          <AuditEventsContent scope={{ tenantId }} />
        ) : (
          <EmptyState title={t('companyDenied')} />
        )
      }
    </CompanyAdminGate>
  )
}
