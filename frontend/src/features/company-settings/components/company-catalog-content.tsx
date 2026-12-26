'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'

import { CountedTabs } from '@/components/shared/counted-tabs'
import { CompanyAdminGate } from './company-admin-gate'
import { CompanyCatalogPolicyTab } from './company-catalog-policy-tab'
import { CompanyCredentialsTab } from './company-credentials-tab'
import { CompanySearchTab } from './company-search-tab'
import { CompanyLlmTab } from './company-llm-tab'
import { CompanyPromptCacheSection } from './company-prompt-cache-section'
import { CompanyModelsTab } from './company-models-tab'

const TABS = ['models', 'credentials', 'search', 'llm', 'catalog'] as const
type Tab = (typeof TABS)[number]

function isTab(value: string): value is Tab {
  return (TABS as readonly string[]).includes(value)
}

export function CompanyCatalogContent({ initialTab }: { initialTab?: string }) {
  const t = useTranslations('orgAdmin.companySettings.catalogPage')
  const [tab, setTab] = useState<Tab>(initialTab && isTab(initialTab) ? initialTab : 'models')

  return (
    <CompanyAdminGate title={t('title')} description={t('description')} requireAdmin>
      {({ tenantId }) => (
        <div className="space-y-4">
          <div className="overflow-x-auto">
            <CountedTabs
              value={tab}
              onValueChange={(value) => (isTab(value) ? setTab(value) : undefined)}
              ariaLabel={t('tabsLabel')}
              tabs={TABS.map((value) => ({ value, label: t(`tabs.${value}`) }))}
            />
          </div>
          {tab === 'search' ? <CompanySearchTab tenantId={tenantId} /> : null}
          {tab === 'models' ? <CompanyModelsTab tenantId={tenantId} /> : null}
          {tab === 'models' ? <CompanyPromptCacheSection tenantId={tenantId} /> : null}
          {tab === 'credentials' ? <CompanyCredentialsTab tenantId={tenantId} /> : null}
          {tab === 'llm' ? <CompanyLlmTab tenantId={tenantId} /> : null}
          {tab === 'catalog' ? <CompanyCatalogPolicyTab tenantId={tenantId} /> : null}
        </div>
      )}
    </CompanyAdminGate>
  )
}
