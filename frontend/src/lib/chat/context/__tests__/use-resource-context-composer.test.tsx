import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { AssistantRuntimeProvider, useAui, useAuiState, useLocalRuntime } from '@assistant-ui/react'
import { describe, expect, it } from 'vitest'

import { mergeWorkingReference, useResourceContextComposer } from '../use-resource-context-composer'

function Wrapper({ children }: { readonly children: ReactNode }) {
  const runtime = useLocalRuntime({ async *run() {} })
  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
}

function useHarness(resetKey: number) {
  return {
    context: useResourceContextComposer(resetKey),
    configured: useAuiState((state) => state.composer.runConfig.custom?.resource_context),
  }
}

describe('useResourceContextComposer', () => {
  it('canonicalizes a DOM quote with a late label before synchronizing run config', async () => {
    const ref = {
      kind: 'conversation',
      id: '11111111-1111-4111-8111-111111111111',
      message_id: 'm',
      quote: '선택',
      label: '원문',
    } as const
    const { result } = renderHook(() => useHarness(0), { wrapper: Wrapper })
    act(() => result.current.context.add(ref))
    await waitFor(() => expect(result.current.configured).toEqual([ref]))
    act(() =>
      result.current.context.update(result.current.context.references[0], {
        ...ref,
        comment: '댓글',
      }),
    )
    await waitFor(() => expect(result.current.configured).toEqual([{ ...ref, comment: '댓글' }]))
  })
  it('keeps strict refs in official run config, supports removal, and clears after acceptance', async () => {
    const ref = {
      kind: 'file',
      id: '11111111-1111-4111-8111-111111111111',
      label: 'brief.txt',
    } as const
    const { result, rerender } = renderHook(({ resetKey }) => useHarness(resetKey), {
      wrapper: Wrapper,
      initialProps: { resetKey: 0 },
    })

    act(() => result.current.context.add(ref))
    expect(result.current.context.references).toEqual([ref])
    await waitFor(() => expect(result.current.configured).toEqual([ref]))

    act(() => result.current.context.remove(ref))
    expect(result.current.context.references).toEqual([])
    await waitFor(() => expect(result.current.configured).toBeUndefined())

    act(() => result.current.context.add(ref))
    rerender({ resetKey: 1 })
    expect(result.current.context.references).toEqual([])
  })
})

it('uses the working version once without overriding a new attachment or comparison', () => {
  const base = {
    id: crypto.randomUUID(),
    kind: 'artifact' as const,
    version_id: crypto.randomUUID(),
  }
  const current = { ...base, working_generation: 1, edit_target_id: crypto.randomUUID() }
  const old = { ...base, version_id: crypto.randomUUID() }
  const other = { kind: 'file' as const, id: crypto.randomUUID() }
  const full = Array.from({ length: 8 }, () => ({
    kind: 'skill' as const,
    id: crypto.randomUUID(),
  }))
  expect(mergeWorkingReference([], current)).toEqual([current])
  expect(mergeWorkingReference([base], current)).toEqual([current])
  for (const refs of [[base, old], [old], [other], [other, base], full]) {
    expect(mergeWorkingReference(refs, current)).toEqual(refs)
  }
})

it('groups separate selections once, pins the working version and keeps independent resources', async () => {
  const ref = {
    kind: 'artifact' as const,
    id: crypto.randomUUID(),
    version_id: crypto.randomUUID(),
    label: '열차.xlsx',
  }
  const current = { ...ref, working_generation: 4 }
  const note = {
    sourceId: crypto.randomUUID(),
    reference: ref,
    versionNumber: 4,
    selection: { quote: '100', start: 0, end: 3, sheet: '예약', cells: 'C8' },
  }
  const other = { ...note, selection: { ...note.selection, cells: 'C9', comment: '두 번째만' } }
  const { result, rerender } = renderHook(
    ({ key }) => useResourceContextComposer(key, [], current),
    { wrapper: Wrapper, initialProps: { key: 1 } },
  )
  act(() => result.current.add(ref))
  act(() => result.current.addNote(note))
  act(() => result.current.addNote(other))
  expect(result.current.addNote(note).kind).toBe('duplicate')
  const items = [
    { ...note.selection, number: 1 },
    { ...other.selection, number: 2 },
  ]
  expect(result.current.references).toEqual([{ ...ref, annotations: { version_number: 4, items } }])
  expect(mergeWorkingReference(result.current.references, current)).toEqual([
    { ...current, annotations: { version_number: 4, items } },
  ])
  act(() => result.current.setNotes([other]))
  expect(result.current.references).toMatchObject([
    { annotations: { items: [{ number: 1, comment: '두 번째만' }] } },
  ])
  act(() => result.current.setNotes([]))
  expect(result.current.references).toEqual([ref])
  act(() => result.current.addNote(note))
  rerender({ key: 2 })
  expect(result.current.notes).toHaveLength(0)
  expect(result.current.references).toEqual([])
})

it('counts inline bindings and existing files against the same eight selection limit', async () => {
  const { result } = renderHook(
    () => ({
      context: useResourceContextComposer(0),
      aui: useAui(),
    }),
    { wrapper: Wrapper },
  )
  const ref = { kind: 'file', id: crypto.randomUUID() } as const
  const bindings = Array.from({ length: 7 }, (_, i) => ({
    kind: 'agent',
    id: crypto.randomUUID(),
    revision: '3',
    key: 'r' + i,
  }))
  const segments = bindings.map((b) => ({ ref: b.key, display: '@기록 담당' }))
  act(() =>
    result.current.aui.composer.setRunConfig({
      custom: { moldy_refs: { version: 1, bindings, segments } },
    }),
  )
  act(() => {
    expect(result.current.context.add(ref).kind).toBe('added')
  })
  act(() => {
    expect(result.current.context.add(ref).kind).toBe('duplicate')
  })
  act(() => {
    expect(result.current.context.add({ ...ref, id: crypto.randomUUID() }).kind).toBe('limit')
  })
  expect(result.current.context.references).toEqual([ref])
  act(() => result.current.context.remove(ref))
  act(() => {
    expect(result.current.context.add(ref).kind).toBe('added')
  })
})
