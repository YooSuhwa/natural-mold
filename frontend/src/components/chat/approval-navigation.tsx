'use client'

import {
  createContext,
  useContext,
  useId,
  useLayoutEffect,
  useRef,
  useMemo,
  type ReactNode,
} from 'react'
import { atom, useAtomValue, useSetAtom, useStore } from 'jotai'
import { Button } from '@/components/ui/button'
import { useTranslations } from 'next-intl'
import { ChatConversationContext } from './conversation-context'

type Target = {
  node: HTMLElement
  conversationId: string | null
  scope: string
  kind: 'request' | 'offer'
}

type Registration = (node: HTMLElement | null) => void | (() => void)

type Navigation = {
  scope: string
  register: Registration
  registerOffer: Registration
  announce: (label: string) => void
}

const NavigationContext = createContext<Navigation | null>(null)
const targetsAtom = atom<readonly Target[]>([])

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
  const scope = useId()
  const setTargets = useSetAtom(targetsAtom)
  const status = useRef<HTMLSpanElement>(null)
  const active = useRef(conversationId)
  useLayoutEffect(() => {
    active.current = conversationId
  }, [conversationId])
  const navigation = useMemo<Navigation>(() => {
    const register =
      (kind: Target['kind']): Registration =>
      (node) => {
        if (!node) return
        const target = { node, conversationId, scope, kind }
        setTargets((current) => [...current, target])
        return () => setTargets((current) => current.filter((item) => item !== target))
      }
    return {
      scope,
      register: register('request'),
      registerOffer: register('offer'),
      announce(label) {
        if (active.current !== conversationId) return
        status.current?.replaceChildren(document.createTextNode(label))
      },
    }
  }, [conversationId, scope, setTargets])
  return (
    <ChatConversationContext.Provider value={conversationId}>
      <NavigationContext.Provider value={navigation}>
        <span
          key={conversationId}
          className="sr-only"
          ref={status}
          role="status"
          aria-atomic="true"
        />
        {children}
      </NavigationContext.Provider>
    </ChatConversationContext.Provider>
  )
}

export function ApprovalShortcut() {
  const navigation = useApprovalNavigation()
  const targets = useAtomValue(targetsAtom).filter(
    (target) => target.scope === navigation?.scope && target.kind === 'request',
  )
  const t = useTranslations('chat.approval')
  if (!targets.length) return null
  return (
    <button
      type="button"
      className="moldy-popover moldy-skip-link"
      onClick={() => {
        const target = targets.find(({ node }) => node.isConnected && node.getClientRects().length)
        target?.node.focus()
      }}
    >
      {t('goToRequest')}
    </button>
  )
}

export function PreviewApprovalNotice({
  conversationId,
  onClose,
}: {
  conversationId: string
  onClose: () => void
}) {
  const t = useTranslations('chat.approval')
  const targets = useAtomValue(targetsAtom).filter(
    (target) => target.conversationId === conversationId,
  )
  const store = useStore()
  const target = targets.find(({ kind }) => kind === 'request') ?? targets[0]
  if (!target) return null
  const required = target.kind === 'request'
  const goToTarget = () => {
    onClose()
    requestAnimationFrame(() => {
      if (!target.node.isConnected || !store.get(targetsAtom).includes(target)) return
      target.node.focus({ preventScroll: true })
      target.node.scrollIntoView?.({ block: 'center' })
    })
  }
  return (
    <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b bg-muted px-3 py-2">
      <span role="status" className="text-sm">
        {t(required ? 'approvalRequired' : 'previewOffer')}
      </span>
      <Button size="sm" onClick={goToTarget}>
        {t(required ? 'goToRequest' : 'goToOffer')}
      </Button>
    </div>
  )
}
