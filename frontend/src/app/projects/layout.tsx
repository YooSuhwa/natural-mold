import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

const PROJECTS_NAMESPACES = [
  'roomDetail',
  'roomAutomation',
  'roomAgents',
  'roomChat',
  'roomTimeline',
  'roomThread',
  'roomWork',
  'roomComposer',
  'roomFiles',
  'roomMetadata',
] as const

export default function ProjectsLayout({ children }: { children: ReactNode }) {
  return <ScopedIntlProvider namespaces={PROJECTS_NAMESPACES}>{children}</ScopedIntlProvider>
}
