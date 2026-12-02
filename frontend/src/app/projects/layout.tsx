import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

const PROJECTS_NAMESPACES = ['roomDetail', 'roomAgents'] as const

export default function ProjectsLayout({ children }: { children: ReactNode }) {
  return <ScopedIntlProvider namespaces={PROJECTS_NAMESPACES}>{children}</ScopedIntlProvider>
}
