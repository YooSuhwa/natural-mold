import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

const SETTINGS_MESSAGE_NAMESPACES = [
  'agent',
  'artifacts',
  'chat',
  'credentials',
  'emergencyStop',
  'featureSettings',
  'guardrailModel',
  'guardrails',
  'marketplace',
  'model',
  'orgAdmin',
  'scheduleCenter',
  'shared',
  'systemCredentials',
  'systemLlm',
  'systemStatus',
  'usage',
] as const

export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <ScopedIntlProvider namespaces={SETTINGS_MESSAGE_NAMESPACES}>{children}</ScopedIntlProvider>
  )
}
