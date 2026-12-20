import { Suspense } from 'react'
import { Dashboard } from '@/features/analytics/dashboard'
import { SettingsShell } from '../_components/settings-shell'

export default function DashboardPage() {
  return (
    <SettingsShell wide>
      <Suspense>
        <Dashboard />
      </Suspense>
    </SettingsShell>
  )
}
