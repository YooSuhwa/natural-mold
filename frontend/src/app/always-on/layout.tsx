import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

const ALWAYS_ON_NAMESPACES = ['roomAutomation', 'roomDetail'] as const

export default function AlwaysOnLayout({ children }: { children: ReactNode }) {
  return <ScopedIntlProvider namespaces={ALWAYS_ON_NAMESPACES}>{children}</ScopedIntlProvider>
}
