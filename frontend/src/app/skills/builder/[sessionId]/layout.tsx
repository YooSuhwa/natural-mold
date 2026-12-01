import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

// 스킬 화면의 번역에 공통 채팅과 모델·사용량 표시 문구를 추가한다.
const BUILDER_CHAT_MESSAGE_NAMESPACES = ['agent', 'chat', 'model', 'skill', 'usage'] as const

export default function SkillBuilderChatLayout({ children }: { children: ReactNode }) {
  return (
    <ScopedIntlProvider namespaces={BUILDER_CHAT_MESSAGE_NAMESPACES}>{children}</ScopedIntlProvider>
  )
}
