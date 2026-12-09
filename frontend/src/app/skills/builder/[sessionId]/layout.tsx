import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

const BUILDER_CHAT_MESSAGE_NAMESPACES = ['agent', 'chat', 'model', 'skill', 'usage'] as const

export default function SkillBuilderChatLayout({ children }: { children: ReactNode }) {
  return (
    <ScopedIntlProvider namespaces={BUILDER_CHAT_MESSAGE_NAMESPACES}>{children}</ScopedIntlProvider>
  )
}
