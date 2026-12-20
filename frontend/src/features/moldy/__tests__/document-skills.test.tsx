import { afterEach, it, expect, vi } from 'vitest'
import { act, fireEvent } from '@testing-library/react'
import { render, screen } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { DocumentSkills, type DocumentSkill } from '../document-skills'

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})
it('refreshes on open, stops when inspection finishes, clears timers and never prepares automatically', async () => {
  vi.useFakeTimers()
  const refresh = vi.fn().mockResolvedValue(undefined)
  const api = vi.spyOn(client, 'apiFetch')
  const view = (state: DocumentSkill['state'], generation = 1) => (
    <DocumentSkills
      key={generation}
      generation={generation}
      items={[{ format: 'pptx', state }]}
      refresh={refresh}
    />
  )
  const tree = render(view('inspecting'))
  const open = async () => {
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '문서 스킬' }))
    })
  }
  const advance = async (ms: number) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  }
  expect(refresh).not.toHaveBeenCalled()
  await open()
  expect(refresh).toHaveBeenCalledTimes(1)
  await advance(5000)
  expect(refresh).toHaveBeenCalledTimes(2)
  tree.rerender(view('sandbox'))
  await advance(60000)
  expect(screen.getByText('격리 실행 설정을 확인해 주세요.')).toBeVisible()
  expect(refresh).toHaveBeenCalledTimes(2)
  tree.rerender(view('restricted'))
  expect(screen.getByText(/조직에서 기본 스킬 배정을 허용해야 해요/)).toBeVisible()
  expect(screen.getByRole('button', { name: '준비 상태 확인 및 연결' })).toBeDisabled()
  await advance(60000)
  expect(refresh).toHaveBeenCalledTimes(2)
  tree.rerender(view('inspecting'))
  tree.rerender(view('inspecting', 2))
  await advance(10000)
  expect(refresh).toHaveBeenCalledTimes(2)
  await open()
  await advance(200000)
  expect(refresh.mock.calls.length).toBeLessThanOrEqual(27)
  expect(api).not.toHaveBeenCalled()
})

it('retries failed reads without requesting installation', async () => {
  const refresh = vi
    .fn()
    .mockRejectedValueOnce(new Error('temporarily unavailable'))
    .mockResolvedValue(undefined)
  const api = vi.spyOn(client, 'apiFetch')
  render(
    <DocumentSkills
      generation={1}
      items={[{ format: 'docx', state: 'pending' }]}
      refresh={refresh}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: '문서 스킬' }))
  fireEvent.click(await screen.findByRole('button', { name: '다시 시도' }))
  expect(await screen.findByText('준비 가능')).toBeVisible()
  expect(refresh).toHaveBeenCalledTimes(2)
  expect(api).not.toHaveBeenCalled()
})
