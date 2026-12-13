'use client'

import {
  createContext,
  useContext,
  useLayoutEffect,
  useRef,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { useTranslations } from 'next-intl'
import { ChatConversationContext } from './conversation-context'

type Navigation = {
  register: (node: HTMLDivElement | null) => void | (() => void)
  announce: (label: string) => void
}

const NavigationContext = createContext<Navigation | null>(null)
const Targets = createContext<readonly HTMLDivElement[]>([])

export function useApprovalNavigation() {
  return useContext(NavigationContext)
}

export function ThreadScope({
  conversationId,
  children,
}: {
  conversationId: string | null
  children: ReactNode
}) {
  const [targets, setTargets] = useState<HTMLDivElement[]>([])
  const status = useRef<HTMLSpanElement>(null)
  const active = useRef(conversationId)
  useLayoutEffect(() => {
    active.current = conversationId
  }, [conversationId])
  const navigation = useMemo<Navigation>(
    () => ({
      register(node) {
        if (!node) return
        setTargets((current) => [...current, node])
        return () => setTargets((current) => current.filter((item) => item !== node))
      },
      announce(label) {
        if (active.current !== conversationId) return
        status.current?.replaceChildren(document.createTextNode(label))
      },
    }),
    [conversationId],
  )
  return (
    <ChatConversationContext.Provider value={conversationId}>
      <NavigationContext.Provider value={navigation}>
        <Targets.Provider value={targets}>
          <span
            key={conversationId}
            className="sr-only"
            ref={status}
            role="status"
            aria-atomic="true"
          />
          {children}
        </Targets.Provider>
      </NavigationContext.Provider>
    </ChatConversationContext.Provider>
  )
}

export function ApprovalShortcut() {
  const targets = useContext(Targets)
  const t = useTranslations('chat.approval')
  if (!targets.length) return null
  return (
    <button
      type="button"
      className="moldy-popover moldy-skip-link"
      onClick={() => {
        const target = targets.find((node) => node.isConnected && node.getClientRects().length)
        target?.focus()
      }}
    >
      {t('goToRequest')}
    </button>
  )
}
