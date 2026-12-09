import { SettingsShell } from '../../_components/settings-shell'
import { PlatformOperatorGate } from '@/features/platform-tenants/components/platform-operator-gate'
import { TenantListContent } from '@/features/platform-tenants/components/tenant-list-content'

export default function PlatformTenantsPage() {
  return (
    <SettingsShell wide>
      <PlatformOperatorGate>
        <TenantListContent />
      </PlatformOperatorGate>
    </SettingsShell>
  )
}
