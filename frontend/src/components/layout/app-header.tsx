'use client'

import { SidebarTrigger } from '@/components/ui/sidebar'
import { BreadcrumbNav } from '@/components/layout/breadcrumb-nav'
import { AssistantSideChatTrigger } from '@/components/agent/assistant-side-chat-trigger'

export function AppHeader() {
  return (
    <header className="flex h-16 min-w-0 shrink-0 items-center gap-3 border-b border-border/70 bg-[var(--moldy-surface-raised)] px-4 backdrop-blur">
      <SidebarTrigger className="lg:hidden cursor-pointer pointer-coarse:size-11" />
      <BreadcrumbNav />
      <AssistantSideChatTrigger />
    </header>
  )
}
