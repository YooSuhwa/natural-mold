'use client'

import { type ReactNode, useContext, useMemo } from 'react'
import { useToolExpansion } from './tool-expansion'
import { ToolRunActive, toolResultMissing } from './tool-status'
import {
  isMainConversationTool,
  mainToolNotStarted,
  privateDraftTool,
  privateDraftSaved,
  writeFailure,
} from '@/lib/chat/tool-result-status'
import { describeTool } from '@/lib/display/tool-labels'
import { useAuiState, type ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { CollapsiblePill } from './collapsible-pill'
import { ToolGroupChildProvider } from './tool-group-child-context'
import { useToolIcon } from './tool-icon-context'
import { isSearchTool, toolGroupLabelKey } from '@/lib/chat/tool-group-meta'
import { parseSearchResults, sourceSummariesFromResults } from '@/lib/chat/search-results'

interface ToolGroupContainerProps {
  readonly toolName: string
  readonly count: number
  readonly running: boolean
  readonly indices: readonly number[]
  readonly children: ReactNode
}

type MessagePartsState = {
  readonly message?: {
    readonly parts?: readonly {
      readonly result?: unknown
      readonly status?: { readonly type: string }
      readonly providerMetadata?: ToolCallMessagePartProps['providerMetadata']
    }[]
  }
}

const SIG_SEP = '\u0000'

function domainInitial(domain: string): string {
  return (
    domain
      .replace(/^www\./, '')
      .charAt(0)
      .toUpperCase() || '?'
  )
}

function SourceBadges({ domains }: { domains: readonly string[] }) {
  if (domains.length === 0) return null
  return (
    <span className="flex -space-x-1.5">
      {domains.slice(0, 3).map((domain) => (
        <span
          key={domain}
          title={domain}
          className="moldy-avatar-chip inline-flex size-5 items-center justify-center text-xs font-semibold"
        >
          {domainInitial(domain)}
        </span>
      ))}
    </span>
  )
}

function aggregateSources(results: readonly unknown[]): {
  domains: string[]
  sourceCount: number
} {
  const seenUrls = new Set<string>()
  const domainCounts = new Map<string, number>()
  for (const raw of results) {
    const sources = sourceSummariesFromResults(parseSearchResults(raw))
    for (const source of sources) {
      if (seenUrls.has(source.url)) continue
      seenUrls.add(source.url)
      domainCounts.set(source.domain, (domainCounts.get(source.domain) ?? 0) + 1)
    }
  }
  const domains = [...domainCounts.entries()]
    .sort((left, right) => right[1] - left[1])
    .map(([domain]) => domain)
  return { domains, sourceCount: seenUrls.size }
}

export function ToolGroupContainer({
  toolName,
  count,
  running,
  indices,
  children,
}: ToolGroupContainerProps) {
  const t = useTranslations('chat.toolGroup')
  const headerIcon = useToolIcon(toolName)
  const search = isSearchTool(toolName)
  const firstCallId = useAuiState((s) => {
    const first = s.message?.parts?.[indices[0]]
    return first && 'toolCallId' in first ? first.toolCallId : undefined
  })
  const expansion = useToolExpansion('group', firstCallId, running)
  const notStarted = useAuiState((s) => {
    if (running) return 0
    const parts = (s as MessagePartsState).message?.parts ?? []
    return indices.filter(
      (i) =>
        writeFailure(parts[i]?.providerMetadata?.agui?.messageMetadata) === 'not_started' ||
        mainToolNotStarted(toolName, parts[i]?.result),
    ).length
  })
  const active = useContext(ToolRunActive)
  const unconfirmed = useAuiState((s) => {
    if (running || active) return 0
    const parts = (s as MessagePartsState).message?.parts ?? []
    return indices.filter((i) => toolResultMissing(parts[i]?.status?.type, parts[i]?.result)).length
  })
  const draftFailed = useAuiState((s) => {
    if (running || toolName !== privateDraftTool) return false
    const parts = (s as MessagePartsState).message?.parts ?? []
    return indices.some((i) => !privateDraftSaved(parts[i]?.result))
  })
  const collectSources = search && !running
  const sourcesSig = useAuiState((s) => {
    if (!collectSources) return ''
    const parts = (s as MessagePartsState).message?.parts ?? []
    const { domains, sourceCount } = aggregateSources(indices.map((i) => parts[i]?.result))
    return sourceCount > 0 ? `${sourceCount}${SIG_SEP}${domains.join(SIG_SEP)}` : ''
  })
  const key = toolGroupLabelKey(toolName)
  const catalog = useTranslations('tool.catalog')
  const label = key ? t(`labels.${key}`) : describeTool(toolName, catalog).display_name

  const { domains, sourceCount } = useMemo(() => {
    if (!sourcesSig) return { domains: [] as string[], sourceCount: 0 }
    const [count, ...doms] = sourcesSig.split(SIG_SEP)
    return { sourceCount: Number(count), domains: doms }
  }, [sourcesSig])
  const showSources = sourceCount > 0

  const meta = showSources ? (
    <span className="flex min-w-0 items-center gap-2">
      <span className="shrink-0">{t('count', { count })}</span>
      <span className="shrink-0 text-muted-foreground/50" aria-hidden>
        ·
      </span>
      <SourceBadges domains={domains} />
      <span className="shrink-0">{t('sourceCount', { count: sourceCount })}</span>
    </span>
  ) : notStarted ? (
    t('notStarted', { count, notStarted })
  ) : unconfirmed ? (
    t('unconfirmed', { count, unconfirmed })
  ) : (
    t('count', { count })
  )

  return (
    <CollapsiblePill
      key={firstCallId}
      kind="tool"
      wrapLabel={isMainConversationTool(toolName)}
      leadingIcon={headerIcon}
      status={
        running
          ? 'loading'
          : notStarted
            ? 'cancelled'
            : draftFailed
              ? 'error'
              : unconfirmed
                ? 'unconfirmed'
                : 'success'
      }
      title={label}
      meta={meta}
      {...expansion}
    >
      <ToolGroupChildProvider>{children}</ToolGroupChildProvider>
    </CollapsiblePill>
  )
}
