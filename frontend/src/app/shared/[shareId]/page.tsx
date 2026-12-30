'use client'

import { use, useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { flushSync } from 'react-dom'
import Link from 'next/link'
import { AlertCircleIcon, ArrowLeftIcon, MessageSquareIcon } from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'

import { AgentAvatar } from '@/components/agent/agent-avatar'
import { AiAnswerNotice } from '@/components/chat/ai-answer-notice'
import { MoldyChat } from '@/components/chat/moldy-chat'
import { isVisibleInPublic } from '@/components/chat/moldy-shared-transcript'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { isPublicShareUnavailable, usePublicShare } from '@/lib/hooks/use-share'
import { formatMediumDate, formatSessionTime } from '@/lib/utils/format-relative-time'
import type { Message } from '@/lib/types'
import type { SharedConversationView } from '@/lib/types/share'

interface PageProps {
  params: Promise<{ shareId: string }>
}

function onVisibilityChange(check: () => void) {
  document.addEventListener('visibilitychange', check)
  return () => document.removeEventListener('visibilitychange', check)
}

export default function SharedConversationPage({ params }: PageProps) {
  const { shareId } = use(params)
  const visible = useSyncExternalStore(
    onVisibilityChange,
    () => !document.hidden,
    () => false,
  )
  const [suspended, setSuspended] = useState(false)
  useEffect(() => {
    const hide = () => flushSync(() => setSuspended(true))
    const restore = () => setSuspended(false)
    window.addEventListener('pagehide', hide)
    window.addEventListener('pageshow', restore)
    return () => {
      window.removeEventListener('pagehide', hide)
      window.removeEventListener('pageshow', restore)
    }
  }, [])
  return visible && !suspended ? (
    <VisibleShare key={shareId} shareId={shareId} />
  ) : (
    <SharedSkeleton />
  )
}

function VisibleShare({ shareId }: { shareId: string }) {
  const { data, isLoading, isError, isFetching, error, refetch } = usePublicShare(shareId)

  if (isLoading || isFetching) return <SharedSkeleton />
  if (isError || !data) {
    if (isPublicShareUnavailable(error)) return <SharedError />
    return <SharedError retry={() => void refetch()} />
  }
  return <SharedArticle data={data} />
}

function SharedArticle({ data: view }: { data: SharedConversationView }) {
  const data = useMemo(() => ({ ...view, agent: { ...view.agent, image_url: null } }), [view])
  const visibleMessages = useMemo(() => data.messages.filter(isVisibleInPublic), [data.messages])
  const requestStopped = data.connection_stop_notice && data.connection_stopped

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <SharedHeader />

      <main className="flex-1">
        <article className="mx-auto w-full max-w-3xl px-5 sm:px-6">
          <Hero data={data} visibleMessages={visibleMessages} />

          {visibleMessages.length === 0 && !requestStopped ? (
            <EmptyConversation />
          ) : (
            <MoldyChat
              preset="shared"
              transcript={{
                messages: data.messages,
                agent: data.agent,
                traces: data.traces,
                connection_stop_notice: data.connection_stop_notice,
                connection_stopped: data.connection_stopped,
              }}
            />
          )}
        </article>
      </main>

      <SharedFooter
        messageCount={visibleMessages.length}
        createdAt={data.conversation_created_at}
      />
    </div>
  )
}

function SharedHeader() {
  const t = useTranslations('sharedConversation')
  return (
    <header className="sticky top-0 z-40 border-b border-border/60 bg-background/80 backdrop-blur">
      <div className="mx-auto flex h-14 max-w-3xl items-center justify-between px-5 sm:px-6">
        <Link
          href="/"
          className="flex items-center gap-2 text-sm font-semibold text-foreground hover:text-primary-strong-text"
        >
          <span className="flex size-7 items-center justify-center rounded-lg bg-primary-strong/15 text-primary-strong-text">
            <span aria-hidden className="text-base">
              M
            </span>
          </span>
          {t('brand')}
        </Link>
        <Link href="/" className="text-xs font-medium text-muted-foreground hover:text-foreground">
          {t('headerCta')}
        </Link>
      </div>
    </header>
  )
}

function Hero({
  data,
  visibleMessages,
}: {
  data: SharedConversationView
  visibleMessages: Message[]
}) {
  const locale = useLocale()

  const t = useTranslations('sharedConversation')
  const readingMinutes = useReadingMinutes(visibleMessages)
  const sharedAt = useMemo(
    () => formatSessionTime(data.shared_at, locale).long,
    [data.shared_at, locale],
  )

  return (
    <section className="pt-16 pb-2 text-center sm:pt-24">
      <p className="text-xs font-semibold text-muted-foreground">{t('eyebrow')}</p>
      <h1 className="mt-5 text-heading wrap-anywhere text-foreground">
        {data.conversation_title ?? t('titleFallback')}
      </h1>

      <div className="mt-10 flex items-center justify-center gap-3">
        <AgentAvatar imageUrl={data.agent.image_url} name={data.agent.name} size="md" />
        <div className="min-w-0 text-left wrap-anywhere">
          <p className="text-sm font-semibold text-foreground">{data.agent.name}</p>
          <p
            className="text-xs tracking-wide text-muted-foreground"
            data-slot="share-hero-shared-at"
          >
            {t('sharedAt', { date: sharedAt })}
          </p>
        </div>
      </div>

      <div className="mt-6 flex flex-col items-center gap-2" data-slot="share-hero-metadata">
        <div
          className="flex flex-wrap items-center justify-center gap-3"
          data-slot="share-hero-summary"
        >
          <Badge variant="secondary">
            <MessageSquareIcon />
            {t('footer.messageCount', { count: visibleMessages.length })}
          </Badge>
          {readingMinutes > 0 && (
            <Badge variant="secondary">
              {readingMinutes < 1
                ? t('readingTime.underOneMinute')
                : t('readingTime.minutes', { minutes: Math.ceil(readingMinutes) })}
            </Badge>
          )}
        </div>
        {data.agent.description ? (
          <p
            className="max-w-lg text-center text-xs leading-relaxed wrap-anywhere text-muted-foreground"
            data-slot="share-hero-description"
          >
            {data.agent.description}
          </p>
        ) : null}
      </div>
    </section>
  )
}

function EmptyConversation() {
  const t = useTranslations('sharedConversation')
  return (
    <div className="py-16 text-center">
      <div className="moldy-empty-icon mx-auto mb-4 size-12">
        <MessageSquareIcon className="size-5 text-primary-foreground" />
      </div>
      <p className="text-sm text-muted-foreground">{t('empty')}</p>
      <AiAnswerNotice />
    </div>
  )
}

function SharedFooter({ messageCount, createdAt }: { messageCount: number; createdAt: string }) {
  const locale = useLocale()

  const t = useTranslations('sharedConversation')
  const dateLabel = useMemo(() => formatMediumDate(createdAt, locale), [createdAt, locale])

  return (
    <footer className="mx-auto mt-10 w-full max-w-3xl px-5 pb-12 sm:px-6">
      <div className="moldy-card p-6 sm:flex sm:items-center sm:justify-between sm:gap-6 sm:p-8">
        <div className="text-center sm:text-left">
          <p className="text-base font-semibold text-foreground">{t('footer.title')}</p>
          <p className="mt-1 text-xs text-muted-foreground">{t('footer.description')}</p>
        </div>
        <Link
          href="/"
          data-variant="solid"
          className="moldy-action-pill moldy-status-success mt-4 w-full sm:mt-0 sm:w-auto"
        >
          {t('footer.cta')}
        </Link>
      </div>

      <div className="mt-6 flex flex-col items-center gap-2 text-xs text-muted-foreground sm:flex-row sm:justify-between">
        <div className="flex items-center gap-2">
          <span>{dateLabel}</span>
          <span className="size-0.5 rounded-full bg-border" />
          <span>{t('footer.messageCount', { count: messageCount })}</span>
        </div>
        <span>{t('footer.madeWith')}</span>
      </div>
    </footer>
  )
}

function SharedSkeleton() {
  return (
    <div className="flex min-h-screen flex-col bg-background">
      <SharedHeader />
      <main className="mx-auto w-full max-w-3xl px-5 pt-16 sm:px-6 sm:pt-24">
        <div className="space-y-6 text-center">
          <Skeleton className="mx-auto h-3 w-24" />
          <Skeleton className="mx-auto h-10 w-2/3" />
          <div className="mx-auto flex w-fit items-center gap-3">
            <Skeleton className="size-10 rounded-full" />
            <div className="space-y-2">
              <Skeleton className="h-3 w-24" />
              <Skeleton className="h-3 w-32" />
            </div>
          </div>
          <div className="mx-auto flex flex-wrap justify-center gap-2">
            <Skeleton className="h-5 w-20 rounded-full" />
            <Skeleton className="h-5 w-24 rounded-full" />
            <Skeleton className="h-5 w-16 rounded-full" />
          </div>
        </div>
        <div className="mt-14 space-y-8">
          <Skeleton className="moldy-skeleton-message ml-auto h-16 w-3/4" />
          <Skeleton className="moldy-skeleton-message h-24 w-3/4" />
        </div>
      </main>
    </div>
  )
}

function SharedError({ retry }: { retry?: () => void }) {
  const t = useTranslations('sharedConversation')
  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-background px-6 text-center">
      <div className="moldy-error-icon mb-4 size-14">
        <AlertCircleIcon className="size-6" />
      </div>
      <h1 className="text-lg font-semibold text-foreground">
        {retry ? t('error.unavailable') : t('error.title')}
      </h1>
      <p className="mt-2 max-w-sm text-sm text-muted-foreground">
        {retry ? t('error.tryLater') : t('error.description')}
      </p>
      {retry && (
        <Button className="mt-6" onClick={retry}>
          {t('error.retry')}
        </Button>
      )}
      <Link href="/" data-variant="solid" className="moldy-action-pill moldy-status-success mt-6">
        <ArrowLeftIcon className="size-4" />
        {t('error.home')}
      </Link>
    </main>
  )
}

function useReadingMinutes(messages: Message[]): number {
  return useMemo(() => {
    const totalWords = messages.reduce((acc, m) => {
      if (typeof m.content !== 'string') return acc
      return acc + m.content.split(/\s+/).filter(Boolean).length
    }, 0)
    return totalWords / 200
  }, [messages])
}
