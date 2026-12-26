import { CompanyCatalogContent } from '@/features/company-settings/components/company-catalog-content'
import { SettingsShell } from '../../_components/settings-shell'

export default async function CompanyModelsPage({
  searchParams,
}: {
  searchParams: Promise<{ tab?: string | string[] }>
}) {
  const { tab } = await searchParams
  return (
    <SettingsShell>
      <CompanyCatalogContent initialTab={typeof tab === 'string' ? tab : undefined} />
    </SettingsShell>
  )
}
