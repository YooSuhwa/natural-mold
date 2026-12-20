import { ScopedIntlProvider } from '@/i18n/scoped-messages'
import { MoldyHome } from '@/features/moldy/home'

export default function HomeRoute() {
  return (
    <ScopedIntlProvider
      namespaces={[
        'moldyHome',
        'approvals',
        'credentials',
        'shared',
        'guardrails',
        'emergencyStop',
        'workflows',
        'featureSettings',
      ]}
    >
      <MoldyHome />
    </ScopedIntlProvider>
  )
}
