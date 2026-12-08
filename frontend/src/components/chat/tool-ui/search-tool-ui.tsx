'use client'

import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useLocale, useTranslations } from 'next-intl'
import { ExternalLinkIcon, GlobeIcon, SearchIcon, SparklesIcon } from 'lucide-react'
import { CollapsiblePill, pillStatusFromAssistantUi } from './collapsible-pill'
import { useIsToolGroupChild } from './tool-group-child-context'
import {
  parseSearchResults,
  sanitizeThumbnailUrl,
  searchAnswerFromResult,
  searchProviderFromResult,
  searchItemSnippet,
  searchItemUrl,
  type SearchResultItem,
} from './search-tool-data'
import { formatDisplayDate, formatDisplayNumber } from '@/lib/utils/display-format'

interface SearchArgs {
  query?: string
  [key: string]: unknown
}

function SearchResultCard({ item }: { item: SearchResultItem }) {
  const t = useTranslations('chat.toolCall.search')
  const url = searchItemUrl(item)
  const thumbnail = sanitizeThumbnailUrl(item.thumbnail)
  const title = item.title
  const snippet = searchItemSnippet(item)
  const locale = useLocale()
  const date = formatDisplayDate(item.published_date, { locale, fallback: '' })

  if (!title && !url) {
    return (
      <div className="rounded-lg border border-border/40 bg-background p-2">
        <p className="moldy-ui-caption leading-relaxed text-foreground/80 line-clamp-3">
          {snippet ?? JSON.stringify(item)}
        </p>
      </div>
    )
  }

  return (
    <div className="rounded-lg border border-border/40 bg-background p-2 transition-colors hover:bg-accent/50">
      <div className="flex items-start gap-2">
        {thumbnail ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={thumbnail}
            alt={title ?? t('thumbnailAlt')}
            loading="lazy"
            referrerPolicy="no-referrer"
            className="size-12 shrink-0 rounded-md border border-border/40 object-cover"
            data-moldy-search-thumbnail="true"
          />
        ) : (
          <GlobeIcon className="mt-0.5 size-3 shrink-0 text-muted-foreground" />
        )}
        <div className="min-w-0 flex-1">
          {(title || url) && (
            <div className="flex items-center gap-1">
              {url ? (
                <a
                  href={url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="truncate moldy-ui-caption font-medium text-primary-strong hover:underline"
                >
                  {title || url}
                </a>
              ) : (
                <span className="truncate moldy-ui-caption font-medium">{title}</span>
              )}
              {url && <ExternalLinkIcon className="size-2.5 shrink-0 text-muted-foreground" />}
            </div>
          )}
          {title && url && (
            <div className="truncate moldy-ui-micro text-muted-foreground">{url}</div>
          )}
          {date && (
            <div className="moldy-ui-micro text-muted-foreground">{t('published', { date })}</div>
          )}
          {item.price !== undefined && (
            <div className="mt-0.5 flex items-center gap-1.5" data-moldy-search-price="true">
              <span className="moldy-ui-caption font-semibold text-foreground">
                {t('price', { price: formatDisplayNumber(item.price) })}
              </span>
              {item.mall_name ? (
                <span className="moldy-ui-micro text-muted-foreground">{item.mall_name}</span>
              ) : null}
            </div>
          )}
          {snippet && (
            <p className="mt-0.5 moldy-ui-caption leading-relaxed text-foreground/70 line-clamp-2">
              {snippet}
            </p>
          )}
        </div>
      </div>
    </div>
  )
}

export function SearchRender({
  args,
  result,
  status,
  isError = false,
  toolName,
}: {
  isError?: boolean
  toolName?: string
  args: SearchArgs
  result?: unknown
  status: { readonly type: string }
}) {
  const t = useTranslations('chat.toolCall.search')
  const isGroupChild = useIsToolGroupChild()
  const isRunning = status.type === 'running'
  const provider = isRunning || isError ? undefined : searchProviderFromResult(result)
  const failed =
    isError ||
    (toolName === 'research_search' &&
      status.type === 'complete' &&
      typeof result === 'string' &&
      !provider)
  const items = failed ? [] : parseSearchResults(result)
  const answer = isRunning || failed ? null : searchAnswerFromResult(result)
  const title = args?.query ? `"${args.query}"` : t('defaultTitle')
  const meta = isRunning
    ? t('running')
    : provider
      ? t('countByProvider', { provider, count: items.length })
      : items.length > 0
        ? t('count', { count: items.length })
        : undefined

  const errorMessage = failed && typeof result === 'string' ? result : undefined
  const hasBody = !isRunning && (items.length > 0 || Boolean(answer) || Boolean(errorMessage))
  const body = hasBody ? (
    <div className="space-y-1.5">
      {errorMessage && <p className="moldy-ui-caption text-foreground">{errorMessage}</p>}
      {answer ? (
        <div
          className="rounded-lg border border-primary-strong/25 bg-primary/5 p-2.5"
          data-moldy-search-answer="true"
        >
          <div className="mb-1 flex items-center gap-1.5 moldy-ui-micro font-semibold uppercase tracking-wider text-primary-strong">
            <SparklesIcon className="size-3" aria-hidden />
            {t('answer')}
          </div>
          <p className="moldy-ui-caption leading-relaxed text-foreground/85">{answer}</p>
        </div>
      ) : null}
      {(toolName === 'research_search' ? items : items.slice(0, 5)).map((item, i) => (
        <SearchResultCard key={i} item={item} />
      ))}
    </div>
  ) : undefined

  return (
    <CollapsiblePill
      kind="tool"
      leadingIcon={SearchIcon}
      status={failed ? 'error' : pillStatusFromAssistantUi(status.type)}
      title={title}
      meta={meta}
      defaultExpanded={!isGroupChild && hasBody}
    >
      {body}
    </CollapsiblePill>
  )
}

export const SEARCH_TOOL_UI_NAMES = [
  'research_search',
  'tavily_search',
  'web_search',
  'naver_search_blog',
  'naver_search_news',
  'naver_search_image',
  'naver_search_shop',
  'naver_search_local',
  'google_search_web',
  'google_search_image',
  'google_search_news',
  'naver_blog_search',
  'naver_news_search',
  'google_search',
  'google_news_search',
] as const

export function SearchToolUI(props: ToolCallMessagePartProps<SearchArgs, unknown>) {
  return <SearchRender {...props} />
}
