'use client'

import { useLayoutEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { useQueryClient } from '@tanstack/react-query'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import {
  EvaluationEditContext,
  isActiveEvaluation,
  skillEvaluationKeys,
  useInvalidateSkillMetricsOnRunCompletion,
  useSkillEvaluationRuns,
  useSkillEvaluationScope,
  useSkillEvaluationSets,
} from '@/lib/hooks/use-skill-evaluations'
import { useInspection } from '@/lib/hooks/use-skill-intakes'
import type { JsonValue } from '@/lib/types/json'
import type {
  SkillEvaluationKind,
  SkillEvaluationRun,
  SkillEvaluationSet,
} from '@/lib/types/skill-evaluation'
import { parseTimestamp } from '@/lib/utils/format-relative-time'

import { SkillAgentEvaluationDetail } from './skill-agent-evaluation-detail'
import { CaseEditor } from './skill-case-editor'
import { EvaluationAccess, useEvaluationAccessCheck } from './skill-evaluation-access'
import { EvaluationHistory } from './skill-evaluation-history'
import { isEvaluationAccessError } from './skill-evaluation-messages'
import { SkillEvaluationRunDetail } from './skill-evaluation-run-detail'
import { SkillEvaluationSetCard } from './skill-evaluation-set-card'
import { SkillFeedbackCard } from './skill-feedback-card'
import { SkillUsageSummaryCard } from './skill-usage-summary-card'
import { SkillVersionPassRatePanel } from './skill-version-pass-rate-panel'
import {
  clearEvaluationSelection,
  defaultEvaluationKind,
  useEvaluationSelection,
} from './use-evaluation-selection'

function currentSnapshot(history: SkillEvaluationRun, listed?: SkillEvaluationRun | null) {
  if (
    !listed ||
    listed.id !== history.id ||
    listed.skill_id !== history.skill_id ||
    listed.evaluation_set_id !== history.evaluation_set_id ||
    (listed.kind ?? 'answer') !== (history.kind ?? 'answer')
  )
    return history
  if (isActiveEvaluation(listed) !== isActiveEvaluation(history)) {
    return isActiveEvaluation(listed) ? history : listed
  }
  return parseTimestamp(listed.updated_at) > parseTimestamp(history.updated_at) ? listed : history
}

type SkillEvaluationTabProps = {
  readonly accessPending?: boolean
  readonly evaluationMode?: 'quoted' | 'disabled'
  readonly canEdit?: boolean
  readonly slug?: string
  readonly currentSkillContentHash?: string | null
  readonly needsCredentialSetup?: boolean
  readonly onOpenCredentials?: () => void
  readonly onRetryAccess?: () => Promise<boolean>
  readonly skillContentHash?: string | null
  readonly skillId: string
}

type Edit = {
  readonly set?: SkillEvaluationSet
  readonly proposals?: readonly JsonValue[]
  readonly source?: { readonly kind: 'keyword' } | { readonly kind: 'run'; readonly setId: string }
}

function noop(): void {}

export function SkillEvaluationTab(props: SkillEvaluationTabProps) {
  return (
    <EvaluationEditContext.Provider value={props.canEdit === true}>
      <ScopedEvaluation {...props} />
    </EvaluationEditContext.Provider>
  )
}

function ScopedEvaluation(props: SkillEvaluationTabProps) {
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const scope = useSkillEvaluationScope()
  const cache = useQueryClient()
  const [tenant, organization, account] = scope.key
  const editorKey = JSON.stringify([props.skillId, tenant, organization, account, true])
  useLayoutEffect(() => {
    if (scope.ready && !props.accessPending && props.canEdit === false)
      clearEvaluationSelection(editorKey)
  }, [editorKey, props.accessPending, props.canEdit, scope.ready])
  if (scope.isLoading) return <Skeleton className="h-32 w-full rounded-lg" />
  if (!scope.ready)
    return (
      <div role="alert">
        {a('accessLost')}
        <Button variant="link" onClick={() => void scope.retry()}>
          {a('reload')}
        </Button>
      </div>
    )
  const key = JSON.stringify([props.skillId, ...scope.key])
  return (
    <EvaluationAccess
      key={key}
      onRetry={props.onRetryAccess}
      onRevoke={() => {
        clearEvaluationSelection(key)
        cache.removeQueries({ queryKey: skillEvaluationKeys.scoped(scope.key, props.skillId) })
      }}
    >
      <EvaluationWorkspace scope={key} {...props} />
    </EvaluationAccess>
  )
}

function EvaluationWorkspace({
  scope,
  onRetryAccess,
  evaluationMode,
  canEdit,
  slug,
  currentSkillContentHash,
  needsCredentialSetup = false,
  onOpenCredentials = noop,
  skillContentHash,
  skillId,
}: SkillEvaluationTabProps & { readonly scope: string }) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const intro = useTranslations('skill.intake')
  const { selection, select, toggle } = useEvaluationSelection(scope)
  const archived = selection.archived && !!canEdit
  const [edit, setEdit] = useState<Edit | null>(null)
  const opener = useRef<HTMLElement | null>(null)
  const defaultOpener = useRef<HTMLButtonElement>(null)
  const activeSets = useSkillEvaluationSets(skillId)
  const showArchive = archived && !!activeSets.data && !isEvaluationAccessError(activeSets.error)
  const archivedSets = useSkillEvaluationSets(showArchive ? skillId : null, true)
  const sets = showArchive ? archivedSets : activeSets
  useEvaluationAccessCheck(sets.error)
  const listDenied = isEvaluationAccessError(sets.error)
  const items = listDenied ? [] : (sets.data ?? [])
  const selected = items.find((set) => set.id === selection.setId) ?? items[0]
  const remembered = selection.setId === selected?.id
  const kind = remembered && selection.kind ? selection.kind : defaultEvaluationKind(selected)
  const runId = remembered ? selection[kind] : undefined
  const history = useSkillEvaluationRuns(skillId, selected?.id, kind)
  const historyDenied = isEvaluationAccessError(history.error)
  const latest = kind === 'agent' ? selected?.latest_agent_run : selected?.latest_run
  const runs = historyDenied
    ? []
    : [...(history.data ?? (latest ? [latest] : []))]
        .filter(
          (run) =>
            (run.kind ?? 'answer') === kind &&
            run.skill_id === skillId &&
            run.evaluation_set_id === selected?.id,
        )
        .map((run) => currentSnapshot(run, latest))
        .sort((lhs, rhs) => rhs.created_at.localeCompare(lhs.created_at))
  const latestSnapshot = latest && runs.find((run) => run.id === latest.id)
  const displayedSet =
    selected && latestSnapshot && latestSnapshot !== latest
      ? { ...selected, [kind === 'agent' ? 'latest_agent_run' : 'latest_run']: latestSnapshot }
      : selected
  const current = historyDenied
    ? null
    : runId
      ? (runs.find((run) => run.id === runId) ?? (latest?.id === runId ? latest : null))
      : (runs[0] ?? latest ?? null)
  const sourceId = edit?.source?.kind === 'run' ? edit.source.setId : undefined
  const sameHistory = sourceId === selected?.id && kind === 'answer'
  const previous = useSkillEvaluationRuns(skillId, sameHistory ? undefined : sourceId, 'answer')
  const showKeyword = !archived && !!canEdit && evaluationMode === 'quoted'
  const inspection = useInspection(skillId, showKeyword || edit?.source?.kind === 'keyword')
  const source =
    edit?.source?.kind === 'keyword'
      ? inspection
      : sourceId
        ? sameHistory
          ? history
          : previous
        : null
  const contentHash = currentSkillContentHash ?? skillContentHash ?? null
  const trackedSets = showArchive
    ? [...(activeSets.data ?? []), ...(archivedSets.data ?? [])]
    : activeSets.data
  useInvalidateSkillMetricsOnRunCompletion(
    listDenied ? null : skillId,
    kind === 'answer' ? runs : undefined,
    listDenied ? undefined : trackedSets,
  )
  if (edit && (listDenied || isEvaluationAccessError(source?.error))) setEdit(null)

  function start(next: Edit) {
    if (edit || !canEdit || archived) return
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setEdit(next)
  }

  function finish() {
    setEdit(null)
    requestAnimationFrame(() => {
      const button = opener.current
      if (button?.isConnected) button.focus()
      else defaultOpener.current?.focus()
    })
  }

  function choose(method: SkillEvaluationKind, id?: string) {
    if (method === 'agent' && kind === method && id && id !== current?.id) {
      const target = runs.find((run) => run.id === id)
      if (target && !isActiveEvaluation(target)) void history.refetch({ cancelRefetch: false })
    }
    select(selected?.id, method, id)
  }

  if (sets.isLoading) return <Skeleton className="h-32 w-full rounded-lg" />

  const toolbar = canEdit && (
    <div className="flex flex-wrap items-center justify-between gap-2">
      {!archived && (
        <Button
          ref={defaultOpener}
          type="button"
          className="min-h-11"
          disabled={!!edit}
          onClick={() => start({})}
        >
          {intro('add')}
        </Button>
      )}
      <Button variant="outline" className="min-h-11" disabled={!!edit} onClick={toggle}>
        {intro(archived ? 'activeSets' : 'archivedSets')}
      </Button>
    </div>
  )
  if (listDenied || (sets.isError && !sets.data))
    return (
      <div role="alert">
        {a(listDenied ? 'accessLost' : 'readFailed')}
        <Button variant="link" onClick={() => void sets.refetch()}>
          {a('reload')}
        </Button>
      </div>
    )
  if (archived && !items.length)
    return (
      <div>
        {toolbar}
        <p>{intro('emptyArchive')}</p>
      </div>
    )
  return (
    <div className="min-w-0 space-y-4">
      {toolbar}
      {edit && canEdit && (
        <CaseEditor
          skillId={skillId}
          slug={slug}
          set={edit.set}
          proposals={edit.proposals}
          onClose={finish}
          onSaved={(set) => {
            setEdit(set ? { set } : {})
            select(set?.id)
          }}
          onCheckEdit={onRetryAccess}
          onReload={async () => (await sets.refetch({ throwOnError: true })).data ?? []}
        />
      )}
      {source?.isError && (
        <div role="alert">
          {a('proposalFailed')}
          <Button variant="link" onClick={() => void source.refetch()}>
            {a('reload')}
          </Button>
        </div>
      )}
      {sets.isError && !edit && (
        <div role="alert">
          {a('readFailed')}
          <Button variant="link" onClick={() => void sets.refetch()}>
            {a('reload')}
          </Button>
        </div>
      )}
      {showKeyword && !inspection.isError && !!inspection.data?.keyword_preview?.length && (
        <KeywordPreview items={inspection.data.keyword_preview} editing={!!edit} onReview={start} />
      )}
      {selected ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(20rem,1fr)]">
          <div className="min-w-0 space-y-4">
            <div className="space-y-3">
              {items.map((set) => {
                const active = selected.id === set.id
                const method = active ? kind : defaultEvaluationKind(set)
                return archived ? (
                  <Button
                    key={set.id}
                    aria-pressed={active}
                    variant={active ? 'secondary' : 'outline'}
                    className="min-h-11 max-w-full"
                    onClick={() => select(set.id, method)}
                  >
                    <span className="truncate">
                      {set.name} · {set.id.slice(0, 8)}
                    </span>
                  </Button>
                ) : (
                  <SkillEvaluationSetCard
                    key={JSON.stringify([set.id, contentHash, evaluationMode, !!edit])}
                    evaluationMode={evaluationMode}
                    canEdit={canEdit}
                    currentSkillContentHash={contentHash}
                    needsCredentialSetup={needsCredentialSetup}
                    onOpenCredentials={onOpenCredentials}
                    onSelect={active ? choose : (next, id) => select(set.id, next, id)}
                    onEdit={() => start({ set })}
                    editing={!!edit}
                    selected={active}
                    selectedRun={active ? current : null}
                    kind={method}
                    set={active && displayedSet ? displayedSet : set}
                    skillId={skillId}
                  />
                )
              })}
            </div>
            {history.isError && source !== history && (
              <div role="alert">
                {a(historyDenied ? 'accessLost' : 'readFailed')}
                <Button variant="link" onClick={() => void history.refetch()}>
                  {a('reload')}
                </Button>
              </div>
            )}
            <EvaluationHistory
              kind={kind}
              runs={runs}
              selected={current?.id}
              isLoading={history.isLoading}
              legacy={evaluationMode === undefined}
              onSelect={choose}
            />
          </div>
          {runId && !current && !history.isLoading ? (
            <p role="status">{a('unavailableRun')}</p>
          ) : current?.summary?.status === 'proposal' &&
            current.case_results &&
            canEdit &&
            !archived ? (
            <div>
              <Button
                variant="outline"
                className="h-auto min-h-11 max-w-full whitespace-normal"
                disabled={!!edit || history.isError}
                onClick={() =>
                  start({
                    proposals: current.case_results ?? [],
                    source: { kind: 'run', setId: selected.id },
                  })
                }
              >
                {intro('reviewProposal')}
              </Button>
            </div>
          ) : current?.kind === 'agent' ? (
            <SkillAgentEvaluationDetail
              key={current.id}
              run={current}
              cases={selected.evals}
              canEdit={!!canEdit}
              currentSkillContentHash={contentHash}
            />
          ) : (
            <SkillEvaluationRunDetail
              key={current?.id}
              canEdit={canEdit}
              currentSkillContentHash={contentHash}
              isLoading={history.isLoading && !current}
              cases={selected.evals}
              run={current}
              skillId={skillId}
            />
          )}
        </div>
      ) : (
        <div className="rounded-lg border border-dashed p-6 text-center">
          <p className="text-sm font-medium">{t('emptyTitle')}</p>
          <p className="mt-1 text-xs text-muted-foreground">{t('emptyDescription')}</p>
        </div>
      )}
      {selected && <SkillVersionPassRatePanel skillId={skillId} />}
      <div className="grid gap-4 lg:grid-cols-2">
        <SkillUsageSummaryCard skillId={skillId} />
        <SkillFeedbackCard skillId={skillId} />
      </div>
    </div>
  )
}

function KeywordPreview({
  items,
  editing,
  onReview,
}: {
  readonly items: readonly { input: string; selected: boolean; expected_skill: string | null }[]
  readonly editing: boolean
  readonly onReview: (draft: Edit) => void
}) {
  const t = useTranslations('skill.intake')
  const correct = items.filter((item) => item.selected === !!item.expected_skill).length
  return (
    <details className="moldy-muted-panel p-3 text-body">
      <summary className="min-h-11 cursor-pointer">
        {t('keyword', { correct, total: items.length })}
      </summary>
      <p className="mt-2">{t('keywordHelp')}</p>
      <ul>
        {items.map((item, i) => (
          <li key={i} className="mt-1 wrap-anywhere">
            {t(item.selected ? 'chosen' : 'skipped')} · {item.input}
          </li>
        ))}
      </ul>
      <Button
        variant="outline"
        className="min-h-11"
        disabled={editing}
        onClick={() =>
          onReview({
            source: { kind: 'keyword' },
            proposals: items.map(({ input, expected_skill }) => ({ input, expected_skill })),
          })
        }
      >
        {t('reviewProposal')}
      </Button>
    </details>
  )
}
