'use client'

import { useContext } from 'react'
import { UnconfirmedEffectContext } from '../context/unconfirmed-effect'
import { toolCallFailed } from '@/lib/chat/tool-result-status'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useLocale, useTranslations } from 'next-intl'
import { ExternalLinkIcon, GlobeIcon, SearchIcon, SparklesIcon } from 'lucide-react'
import { useToolExpansion } from './tool-expansion'
import { useToolStatusType } from './tool-status'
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
        <p className="text-xs leading-relaxed text-foreground/80 line-clamp-3">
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
                  className="truncate text-xs font-medium text-primary-strong-text hover:underline"
                >
                  {title || url}
                </a>
              ) : (
                <span className="truncate text-xs font-medium">{title}</span>
              )}
              {url && <ExternalLinkIcon className="size-2.5 shrink-0 text-muted-foreground" />}
            </div>
          )}
          {title && url && <div className="truncate text-xs text-muted-foreground">{url}</div>}
          {date && <div className="text-xs text-muted-foreground">{t('published', { date })}</div>}
          {item.price !== undefined && (
            <div className="mt-0.5 flex items-center gap-1.5" data-moldy-search-price="true">
              <span className="text-xs font-semibold text-foreground">
                {t('price', { price: formatDisplayNumber(item.price) })}
              </span>
              {item.mall_name ? (
                <span className="text-xs text-muted-foreground">{item.mall_name}</span>
              ) : null}
            </div>
          )}
          {snippet && (
            <p className="mt-0.5 text-xs leading-relaxed text-foreground/70 line-clamp-2">
              {snippet}
            </p>
          )}
        </div>
      </div>
    </div>
  )
}

function searchFailure(message: string, unconfirmed: boolean) {
  if (/temporarily unavailable|Retry later/i.test(message))
    return unconfirmed ? 'unconfirmed' : 'temporary'
  if (/search_outcome_unknown|search_already_dispatched/.test(message)) return 'unconfirmed'
  if (/execution_path_unsupported/.test(message)) return 'unsupported'
  if (/approved organization search connection/.test(message)) return 'connection'
  if (/search_connection_changed/.test(message)) return 'changed'
  if (/price_required|search_not_configured|search_key_unavailable/.test(message)) return 'company'
  if (/budget is exhausted|limit is exhausted/.test(message)) return 'limit'
  if (/requested period|unsupported_period|capability_unsupported/.test(message)) return 'period'
  if (
    /search_access_revoked|provider_disabled|providers are not enabled|not permitted|not authorized/.test(
      message,
    )
  )
    return 'policy'
  return unconfirmed ? 'unconfirmed' : 'unknown'
}

export function SearchRender({
  toolCallId,
  args,
  result,
  status,
  isError = false,
  toolName,
}: {
  isError?: boolean
  toolCallId?: string
  toolName?: string
  args: SearchArgs
  result?: unknown
  status: { readonly type: string }
}) {
  const t = useTranslations('chat.toolCall.search')
  const unconfirmed = useContext(UnconfirmedEffectContext)
  const isGroupChild = useIsToolGroupChild()
  const statusType = useToolStatusType(status.type, result)
  const isRunning = statusType === 'running' || statusType === 'requires-action'
  const cancelled = statusType === 'incomplete'
  const managed = toolName === 'research_search' || toolName === 'tavily_search'
  const complete = statusType === 'complete' && !isError
  const provider = complete ? searchProviderFromResult(result, toolName) : undefined
  const missing = statusType === 'unconfirmed' && !isError
  const failed = !cancelled && !missing && (isError || (managed && !isRunning && !provider))
  const items = complete && !failed ? parseSearchResults(result) : []
  const answer = complete && !failed ? searchAnswerFromResult(result) : null
  const title = args?.query ? `"${args.query}"` : t('defaultTitle')
  const meta = cancelled
    ? t('cancelled')
    : missing
      ? t('unconfirmed')
      : isRunning
        ? t('running')
        : provider
          ? t('countByProvider', { provider, count: items.length })
          : items.length > 0
            ? t('count', { count: items.length })
            : undefined

  const detail = typeof result === 'string' ? result : ''
  const errorMessage = failed
    ? managed
      ? t(`failure.${searchFailure(detail, unconfirmed)}`)
      : detail
    : missing && managed && unconfirmed
      ? t('failure.unconfirmed')
      : undefined
  const hasBody = !isRunning && (items.length > 0 || Boolean(answer) || Boolean(errorMessage))
  const body = hasBody ? (
    <div className="space-y-1.5">
      {errorMessage && <p className="break-keep text-xs text-foreground">{errorMessage}</p>}
      {managed && provider && <p className="text-xs text-muted-foreground">{t('excerpts')}</p>}
      {answer ? (
        <div
          className="rounded-lg border border-primary-strong/25 bg-primary/5 p-2.5"
          data-moldy-search-answer="true"
        >
          <div className="mb-1 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-primary-strong-text">
            <SparklesIcon className="size-3" aria-hidden />
            {t('answer')}
          </div>
          <p className="text-xs leading-relaxed text-foreground/85">{answer}</p>
        </div>
      ) : null}
      {(toolName === 'research_search' ? items : items.slice(0, 5)).map((item, i) => (
        <SearchResultCard key={i} item={item} />
      ))}
    </div>
  ) : undefined

  const expansion = useToolExpansion('call', toolCallId, !isGroupChild && hasBody)
  return (
    <CollapsiblePill
      key={toolCallId}
      kind="tool"
      leadingIcon={SearchIcon}
      status={failed ? 'error' : pillStatusFromAssistantUi(statusType)}
      title={title}
      meta={meta}
      {...expansion}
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
  return <SearchRender {...props} isError={toolCallFailed(props)} />
}
