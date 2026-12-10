import { Suspense, type ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'
import { SkillStudioShell } from './_components/skill-studio-shell'

const SKILL_MESSAGE_NAMESPACES = ['credentials', 'marketplace', 'skill'] as const

export default function SkillsLayout({ children }: { children: ReactNode }) {
  return (
    <ScopedIntlProvider namespaces={SKILL_MESSAGE_NAMESPACES}>
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <Suspense fallback={null}>
          <SkillStudioShell />
        </Suspense>
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{children}</div>
      </div>
    </ScopedIntlProvider>
  )
}
