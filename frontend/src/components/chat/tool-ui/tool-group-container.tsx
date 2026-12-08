'use client'

import { type ReactNode, useMemo } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { CollapsiblePill } from './collapsible-pill'
import { ToolGroupChildProvider } from './tool-group-child-context'
import { useToolIcon } from './tool-icon-context'
import { isSearchTool, toolGroupLabelKey } from '@/lib/chat/tool-group-meta'
import { parseSearchResults, sourceSummariesFromResults } from '@/lib/chat/search-results'

// ──────────────────────────────────────────────
// ToolGroupContainer — 연속 같은 도구 호출(N≥2)을 1개 컨테이너로 묶는 비주얼.
//
// 그룹핑 로직은 공식 `MessagePrimitive.GroupedParts`가 담당하고, 이 컴포넌트는
// 헤더 라벨("웹 검색 · 10회")과 펼침/접힘 비주얼만 책임진다.
//
// 검색류 도구(isSearchTool)면 헤더에 출처 집계(도메인 배지 + "출처 N개")를
// 추가로 띄운다 — 그룹이 접혀 있어도 어떤 출처를 몇 개 찾았는지 보인다. 집계는
// 렌더 시점에 그룹의 각 tool-call 결과(`s.message.parts[i].result`)에서 계산한다.
// 비-검색 그룹(파일류 등)은 출처 개념이 없으므로 집계 행을 붙이지 않는다.
//
// running→done 자동 펼침/접힘은 부모 render fn이 `key={running ? 'running' : 'done'}`
// 로 remount하여 `defaultExpanded`(uncontrolled)를 다시 평가하게 만든다 — React 19
// effect-setState 금지 규칙에 맞춘 프로젝트 표준 패턴(AGENTS.md).
// ──────────────────────────────────────────────

interface ToolGroupContainerProps {
  /** 그룹된 도구명. 라벨 매핑이 없으면 toolName 자체를 라벨로 쓴다. */
  readonly toolName: string
  readonly count: number
  /** 그룹 내 호출이 하나라도 진행 중인지. true면 펼친 상태로 표시. */
  readonly running: boolean
  /**
   * 그룹에 속한 part들의 message.parts 내 인덱스. 검색류 그룹의 출처 집계를
   * 위해 각 part의 result를 읽는 데 쓴다. (비-검색 그룹은 무시.)
   */
  readonly indices: readonly number[]
  /** 그룹 내부의 개별 도구 호출 UI(공식 GroupedParts가 렌더한 subtree). */
  readonly children: ReactNode
}

type MessagePartsState = {
  readonly message?: { readonly parts?: readonly { readonly result?: unknown }[] }
}

/** 출처 시그니처 구분자 — 도메인/URL에 절대 나타나지 않는 제어문자. */
const SIG_SEP = '\u0000'

function domainInitial(domain: string): string {
  return (
    domain
      .replace(/^www\./, '')
      .charAt(0)
      .toUpperCase() || '?'
  )
}

/** 도메인 이니셜을 moldy-avatar-chip 스택으로 표시 (legacy DeepResearch SourceBadges 미러, 최대 3개). */
function SourceBadges({ domains }: { domains: readonly string[] }) {
  if (domains.length === 0) return null
  return (
    <span className="flex -space-x-1.5">
      {domains.slice(0, 3).map((domain) => (
        <span
          key={domain}
          title={domain}
          className="moldy-avatar-chip inline-flex size-5 items-center justify-center moldy-ui-micro font-semibold"
        >
          {domainInitial(domain)}
        </span>
      ))}
    </span>
  )
}

/** 그룹의 각 tool-call 결과에서 출처를 집계 — URL로 dedup, 도메인은 빈도순 정렬. */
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
  const collectSources = search && !running
  // useAuiState는 훅 규칙상 항상 호출한다. 핵심: selector는 reference-stable 값을
  // 돌려줘야 한다. message.parts는 assistant-ui store가 매 snapshot 새 배열로
  // derive하므로(공식 GroupedParts도 useShallow로 감싼다), indices.map(...) 같은
  // 새 배열을 그대로 반환하면 useAuiState(useSyncExternalStore, Object.is)가 매번
  // 불일치로 보고 "Maximum update depth exceeded" 무한 리렌더가 난다. zustand/shallow는
  // 직접 의존이 아니라 못 쓰므로, selector 안에서 집계까지 끝내 내용이 같으면 동일한
  // 문자열을 돌려주도록 안정화한다(비-검색·진행 중에는 빈 문자열 = 안정).
  const sourcesSig = useAuiState((s) => {
    if (!collectSources) return ''
    const parts = (s as MessagePartsState).message?.parts ?? []
    const { domains, sourceCount } = aggregateSources(indices.map((i) => parts[i]?.result))
    return sourceCount > 0 ? `${sourceCount}${SIG_SEP}${domains.join(SIG_SEP)}` : ''
  })
  const key = toolGroupLabelKey(toolName)
  const label = key ? t(`labels.${key}`) : toolName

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
  ) : (
    t('count', { count })
  )

  return (
    <CollapsiblePill
      kind="tool"
      leadingIcon={headerIcon}
      status={running ? 'loading' : 'success'}
      title={label}
      meta={meta}
      defaultExpanded={running}
    >
      <ToolGroupChildProvider>{children}</ToolGroupChildProvider>
    </CollapsiblePill>
  )
}
