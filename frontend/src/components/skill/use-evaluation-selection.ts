'use client'

import { useLocale } from 'next-intl'
import { useLayoutEffect, useState } from 'react'

import type { SkillEvaluationKind, SkillEvaluationSet } from '@/lib/types/skill-evaluation'

type Selection = {
  readonly scope: string
  readonly archived: boolean
  readonly setId?: string
  readonly kind?: SkillEvaluationKind
  readonly agent?: string
  readonly answer?: string
}

export function defaultEvaluationKind(set?: SkillEvaluationSet) {
  return set?.latest_agent_run && !set.latest_run ? 'agent' : 'answer'
}

function restore(scope: string): Selection {
  const saved = typeof window === 'undefined' ? null : window.history.state?.skillEvaluation
  if (saved?.scope !== scope || typeof saved.archived !== 'boolean')
    return { scope, archived: false }
  return {
    scope,
    archived: saved.archived,
    setId: typeof saved.setId === 'string' ? saved.setId : undefined,
    kind: saved.kind === 'agent' || saved.kind === 'answer' ? saved.kind : undefined,
    agent: typeof saved.agent === 'string' ? saved.agent : undefined,
    answer: typeof saved.answer === 'string' ? saved.answer : undefined,
  }
}

function remember(selection: Selection) {
  window.history.replaceState({ ...window.history.state, skillEvaluation: selection }, '')
}

export function clearEvaluationSelection(scope: string) {
  const state = window.history.state
  if (state?.skillEvaluation?.scope !== scope) return
  const next = { ...state }
  delete next.skillEvaluation
  window.history.replaceState(next, '')
}

export function useEvaluationSelection(scope: string) {
  const locale = useLocale()
  const [address] = useState(() => (typeof window === 'undefined' ? null : window.location.href))
  const [selection, setSelection] = useState(() => restore(scope))
  useLayoutEffect(() => {
    if (address !== window.location.href || selection.scope !== scope) return
    if (!selection.archived && !selection.setId) return
    if (!window.history.state?.skillEvaluation) remember(selection)
  }, [address, locale, scope, selection])

  function update(next: Selection) {
    setSelection(next)
    remember(next)
  }

  function select(setId?: string, kind?: SkillEvaluationKind, runId?: string) {
    const previous =
      setId && selection.setId === setId ? selection : { scope, archived: selection.archived }
    update({ ...previous, setId, kind, ...(runId && kind ? { [kind]: runId } : {}) })
  }

  return { selection, select, toggle: () => update({ scope, archived: !selection.archived }) }
}
