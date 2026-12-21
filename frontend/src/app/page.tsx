import { ScopedIntlProvider } from '@/i18n/scoped-messages'
import { MoldyHome } from '@/features/moldy/home'

export default async function HomeRoute({
  searchParams,
}: {
  searchParams: Promise<{ moldy?: string | string[] }>
}) {
  const { moldy } = await searchParams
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
      <MoldyHome initialSeparate={moldy === 'separate'} />
    </ScopedIntlProvider>
  )
}
