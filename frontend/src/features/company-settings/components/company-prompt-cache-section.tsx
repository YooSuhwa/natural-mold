'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import { useSavePromptCache, useTenantModels } from '@/lib/hooks/use-tenant-catalog'
import type { PromptCacheSetting } from '@/lib/types/tenant-admin'
import { OrgMultiSelect } from './org-multi-select'

export function CompanyPromptCacheSection({ tenantId }: { tenantId: string }) {
  const setting = useTenantModels(tenantId).data?.prompt_cache
  return setting ? (
    <PromptCacheEditor key={setting.updated_at} tenantId={tenantId} setting={setting} />
  ) : null
}

function PromptCacheEditor({
  tenantId,
  setting,
}: {
  tenantId: string
  setting: PromptCacheSetting
}) {
  const t = useTranslations('orgAdmin.companySettings.models.promptCache')
  const [orgIds, setOrgIds] = useState(setting.org_ids)
  const mutation = useSavePromptCache(tenantId)
  const message = useOrgErrorMessage()
  function save(ids: string[] | null) {
    mutation.mutate(
      { orgIds: ids, version: setting.updated_at },
      {
        onSuccess: () => toast.success(t('saved')),
        onError: (error) => toast.error(message(error)),
      },
    )
  }
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      <p className="text-sm text-muted-foreground">{t(setting.source)}</p>
      <OrgMultiSelect
        tenantId={tenantId}
        legend={t('organizations')}
        value={orgIds}
        onChange={(ids) => setOrgIds(ids ?? [])}
      />
      <div className="flex gap-2">
        <Button size="sm" disabled={mutation.isPending} onClick={() => save(orgIds)}>
          {t('save')}
        </Button>
        {setting.source === 'company' && (
          <Button
            size="sm"
            variant="outline"
            disabled={mutation.isPending}
            onClick={() => save(null)}
          >
            {t('inherit')}
          </Button>
        )}
      </div>
    </SettingsSectionCard>
  )
}
