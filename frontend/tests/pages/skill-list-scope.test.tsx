import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { useSkillListState } from '@/app/skills/_components/use-skill-list-state'

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '')
})

it.each([
  ['a different account', 'user-2', 'org-1'],
  ['a different organization', 'user-1', 'org-2'],
  ['an unknown session', null, null],
] as const)(
  'restores list context only within its owner and clears it for %s',
  async (_, user, org) => {
    const first = renderHook(() => useSkillListState('user-1', 'org-1'))
    act(() => {
      first.result.current.update({ kind: 'package' })
      first.result.current.setInput('weekly')
    })
    await waitFor(() => expect(first.result.current.view.search).toBe('weekly'))
    act(() => first.result.current.remember('skill-1', 2))
    first.unmount()
    const same = renderHook(() => useSkillListState('user-1', 'org-1'))
    expect(same.result.current.view).toMatchObject({
      search: 'weekly',
      kind: 'package',
      page: 2,
      focusId: 'skill-1',
    })
    same.unmount()
    const next = renderHook(() => useSkillListState(user, org))
    expect(next.result.current.input).toBe('')
    expect(next.result.current.view).toEqual({
      search: '',
      kind: 'all',
      state: 'all',
      page: 0,
      focusId: null,
    })
  },
)
