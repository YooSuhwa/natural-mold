'use client'

import { useEffect, useState } from 'react'
import {
  SKILL_STATE_FILTERS,
  type SkillKindFilter,
  type SkillStateFilter,
} from '@/lib/skill-state-filters'

type View = {
  kind: SkillKindFilter
  state: SkillStateFilter
  search: string
  focusId: string | null
  page: number
}
const initial: View = { kind: 'all', state: 'all', search: '', focusId: null, page: 0 }

function savedView(userId: string | null, organizationId: string | null): View {
  if (typeof window === 'undefined') return initial
  const saved = window.history.state?.skillList
  if (
    !userId ||
    !organizationId ||
    saved?.userId !== userId ||
    saved?.organizationId !== organizationId ||
    typeof saved.search !== 'string' ||
    !['all', 'text', 'package'].includes(saved.kind) ||
    !SKILL_STATE_FILTERS.includes(saved.state) ||
    typeof saved.focusId !== 'string' ||
    !Number.isSafeInteger(saved.page) ||
    saved.page < 0
  )
    return initial
  const { kind, state, search, focusId, page } = saved
  return { kind, state, search, focusId, page }
}

export function useSkillListState(userId: string | null, organizationId: string | null) {
  const [view, set] = useState(() => savedView(userId, organizationId))
  const [input, setInput] = useState(view.search)
  const [composing, setComposing] = useState(false)
  const update = (delta: Partial<View>) =>
    set((prev) => ({ ...prev, ...delta, page: 0, focusId: null }))
  useEffect(() => {
    if (composing || input === view.search) return
    const timer = setTimeout(
      () => set((prev) => ({ ...prev, search: input, focusId: null, page: 0 })),
      250,
    )
    return () => clearTimeout(timer)
  }, [input, composing, view.search])

  function remember(focusId: string, page: number) {
    window.history.replaceState(
      {
        ...window.history.state,
        skillList:
          userId && organizationId ? { ...view, focusId, page, userId, organizationId } : null,
      },
      '',
    )
  }
  function reset() {
    setInput('')
    set(initial)
  }
  return { view, update, input, setInput, setComposing, remember, reset }
}
