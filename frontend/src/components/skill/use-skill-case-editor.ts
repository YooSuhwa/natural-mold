import { useLayoutEffect, useRef, useState } from 'react'

import { apiFetch, ApiError } from '@/lib/api/client'
import {
  fetchEvaluationSet,
  fetchEvaluationSets,
  stringifyCaseJson,
} from '@/lib/api/skill-case-json'
import { useRegisterUnsavedOrgDraft } from '@/lib/org-scope/unsaved-drafts'
import type { JsonValue } from '@/lib/types/json'
import type { SkillEvaluationSet } from '@/lib/types/skill-evaluation'
import {
  draftCase,
  hasOversizedCase,
  newCase,
  readyToSave,
  type DraftCase,
} from './skill-case-draft'

export type EditorProps = {
  readonly skillId: string
  readonly slug?: string
  readonly set?: SkillEvaluationSet
  readonly proposals?: readonly JsonValue[]
  readonly onClose: () => void
  readonly onSaved?: (set: SkillEvaluationSet | null) => void
  readonly onReload?: () => Promise<readonly SkillEvaluationSet[]>
  readonly onCheckEdit?: () => Promise<boolean>
}

type Revision = {
  readonly kind: 'revision'
  readonly code: 'stale_version' | 'version_required'
  readonly id: string
  readonly latest?: string | null
}
type Refresh =
  | Revision
  | { readonly kind: 'access' }
  | { readonly kind: 'saved' | 'hidden'; readonly revision: number }
type WriteProblem = 'caseTooLarge' | 'invalidCases' | 'invalidSet' | 'saveFailed' | 'hideFailed'
type State =
  | { readonly kind: 'editing' | 'create'; readonly problem?: WriteProblem }
  | { readonly kind: 'changed' }
  | { readonly kind: 'reload'; readonly request: Refresh; readonly failed: boolean }
  | { readonly kind: 'review'; readonly latest: SkillEvaluationSet }
type Activity = 'saving' | 'hiding' | 'loading' | 'checking'
type VisibleSet = SkillEvaluationSet & { readonly latest_visible_id?: string | null }

function writeProblem(error: unknown, hide: boolean, rows: readonly DraftCase[]): WriteProblem {
  if (hide) return 'hideFailed'
  if (!(error instanceof ApiError) || error.status !== 422) return 'saveFailed'
  if (error.code === 'invalid_cases') return 'invalidCases'
  if (error.code === 'VALIDATION_ERROR' && hasOversizedCase(rows)) return 'caseTooLarge'
  return 'invalidSet'
}

function versionError(error: unknown, id: string | undefined): Revision | null {
  if (!id || !(error instanceof ApiError)) return null
  const { code } = error
  if (
    !(code === 'stale_version' && error.status === 412) &&
    !(code === 'version_required' && error.status === 428)
  )
    return null
  const latest = error.details?.latest
  return {
    kind: 'revision',
    id,
    code,
    latest: typeof latest === 'string' || latest === null ? latest : undefined,
  }
}

function accessLost(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status)
}

async function getSuccessor(
  skillId: string,
  request: Revision,
  sets: readonly VisibleSet[],
  signal: AbortSignal,
): Promise<VisibleSet | null> {
  function active(id: string | null | undefined) {
    return sets.find(
      (item) =>
        item.skill_id === skillId &&
        item.id === id &&
        (item.latest_visible_id === undefined || item.latest_visible_id === item.id),
    )
  }
  const { id, code, latest } = request
  const target = latest === undefined && code === 'version_required' ? id : latest
  const visible = active(target)
  if (visible) return visible
  if (target === null) {
    if (!active(id)) return null
    throw new Error('evaluation_revision_unavailable')
  }

  const source = await fetchEvaluationSet(`/api/skills/${skillId}/evaluations/${id}`, { signal })
  if (source.id === id && source.skill_id === skillId) {
    const successor = active(source.latest_visible_id)
    if (successor) return successor
    if (source.latest_visible_id === null && !active(id)) return null
  }
  throw new Error('evaluation_revision_unavailable')
}

export function useSkillCaseEditor({
  skillId,
  slug,
  set,
  proposals,
  onClose,
  onSaved,
  onReload,
  onCheckEdit,
}: EditorProps) {
  const path = `/api/skills/${skillId}/evaluations`
  const [base, setBase] = useState(set)
  const [draft, setDraft] = useState(() => ({
    name: set?.name ?? '',
    rows: (proposals ?? set?.evals)?.map(draftCase) ?? [newCase(slug)],
    revision: 0,
  }))
  const [savedRevision, setSavedRevision] = useState(0)
  const [state, setState] = useState<State>({ kind: 'editing' })
  const [activity, setActivity] = useState<Activity | null>(null)
  const edits = useRef(0)
  const pending = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => pending.current?.abort(), [])
  const dirty = draft.revision !== savedRevision
  useRegisterUnsavedOrgDraft(dirty)
  const waiting = state.kind === 'review' || state.kind === 'reload'
  const canWrite = !waiting && !activity
  const canSave = Boolean(
    canWrite && draft.name.trim() && draft.rows.length && draft.rows.every(readyToSave),
  )
  const canHide = canWrite && state.kind !== 'create' && !!base
  const hiding =
    activity === 'hiding' || (state.kind === 'reload' && state.request.kind === 'hidden')

  function edit(patch: { name: string } | { rows: DraftCase[] }) {
    if ((state.kind === 'editing' || state.kind === 'create') && state.problem) {
      setState({ kind: state.kind })
    }
    const revision = ++edits.current
    setDraft((previous) => ({ ...previous, ...patch, revision }))
  }

  function close() {
    pending.current?.abort()
    onClose()
  }

  async function checkCreateAccess(signal: AbortSignal) {
    setActivity('checking')
    try {
      if (!onCheckEdit) throw new Error('evaluation_permission_unavailable')
      const allowed = await onCheckEdit()
      if (signal.aborted) return false
      if (allowed !== true) close()
      return allowed === true
    } catch (error) {
      if (signal.aborted) return false
      if (accessLost(error)) close()
      else setState({ kind: 'reload', request: { kind: 'access' }, failed: true })
      return false
    }
  }

  async function refresh(request: Refresh, signal: AbortSignal) {
    if (request.kind === 'access') {
      if (await checkCreateAccess(signal)) setState({ kind: 'create' })
      return
    }
    setActivity('loading')
    setState({ kind: 'reload', request, failed: false })
    try {
      const sets = await (onReload ? onReload() : fetchEvaluationSets(path, { signal }))
      if (signal.aborted) return
      if (request.kind === 'revision') {
        const latest = await getSuccessor(skillId, request, sets, signal)
        if (signal.aborted) return
        if (latest) setState({ kind: 'review', latest })
        else if (await checkCreateAccess(signal)) setState({ kind: 'create' })
      } else if (request.kind === 'hidden' || edits.current === request.revision) {
        close()
      } else {
        setState({ kind: 'changed' })
      }
    } catch (error) {
      if (signal.aborted) return
      if (accessLost(error)) close()
      else setState({ kind: 'reload', request, failed: true })
    }
  }

  async function submit(action: 'save' | 'hide' | 'reload') {
    if (pending.current) return
    if ((action === 'save' && !canSave) || (action === 'hide' && !canHide)) return
    const controller = new AbortController()
    pending.current = controller
    const { signal } = controller
    const target = state.kind === 'create' ? undefined : base?.id
    try {
      if (action === 'reload') {
        if (state.kind === 'reload') await refresh(state.request, signal)
        return
      }
      if (state.kind === 'create' && !(await checkCreateAccess(signal))) return
      const hide = action === 'hide'
      setActivity(hide ? 'hiding' : 'saving')
      const url = target ? path + '/' + target : path
      const headers = target ? { 'If-Match': '"' + target + '"' } : undefined
      let result: SkillEvaluationSet | undefined
      if (hide) {
        await apiFetch<void>(url, { method: 'DELETE', headers, signal })
      } else {
        result = await fetchEvaluationSet(url, {
          method: target ? 'PUT' : 'POST',
          headers,
          body: stringifyCaseJson({
            name: draft.name,
            evals: draft.rows.map((row) => row.source),
            description: base?.description,
          }),
          signal,
        })
      }
      if (signal.aborted) return
      if (!hide && (!result?.id || result.skill_id !== skillId || result.id === target)) {
        throw new Error('evaluation_revision_unavailable')
      }
      setBase(result)
      setSavedRevision(draft.revision)
      onSaved?.(result ?? null)
      await refresh({ kind: hide ? 'hidden' : 'saved', revision: draft.revision }, signal)
    } catch (error) {
      if (signal.aborted) return
      if (accessLost(error)) {
        close()
        return
      }
      const request = versionError(error, target)
      if (request) setState({ kind: 'reload', request, failed: false })
      else
        setState({
          kind: state.kind === 'create' ? 'create' : 'editing',
          problem: writeProblem(error, action === 'hide', draft.rows),
        })
    } finally {
      if (controller === pending.current) {
        pending.current = null
        if (!signal.aborted) setActivity(null)
      }
    }
  }

  function acceptLatest() {
    if (state.kind !== 'review') return
    setBase(state.latest)
    setState({ kind: 'editing' })
  }

  return {
    base,
    draft,
    edit,
    dirty,
    canSave,
    canHide,
    hiding,
    activity,
    state,
    submit,
    close,
    acceptLatest,
  }
}
