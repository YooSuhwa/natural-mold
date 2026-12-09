import { SettingsShell } from '../../../_components/settings-shell'
import { PlatformOperatorGate } from '@/features/platform-tenants/components/platform-operator-gate'
import { TenantDetailContent } from '@/features/platform-tenants/components/tenant-detail-content'

export default async function PlatformTenantDetailPage({
  params,
}: {
  params: Promise<{ tenantId: string }>
}) {
  const { tenantId } = await params
  return (
    <SettingsShell>
      <PlatformOperatorGate>
        <TenantDetailContent tenantId={tenantId} />
      </PlatformOperatorGate>
    </SettingsShell>
  )
}
