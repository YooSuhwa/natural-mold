import { act, fireEvent } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { NextIntlClientProvider } from 'next-intl'

import en from '../../../../messages/en.json'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { ApiError } from '@/lib/api/client'
import { hasUnsavedOrgDrafts } from '@/lib/org-scope/unsaved-drafts'
import { CaseEditor } from '../skill-case-editor'

const api = vi.hoisted(() => vi.fn<typeof import('@/lib/api/client').apiFetch>())

vi.mock('@/lib/api/client', async (original) => ({
  ...(await original<typeof import('@/lib/api/client')>()),
  apiFetch: api,
  apiFetchText: async (...args: Parameters<typeof api>) => JSON.stringify(await api(...args)),
}))

const path = '/api/skills/skill/evaluations'
const first = {
  id: 'old',
  skill_id: 'skill',
  name: 'first',
  created_at: '',
  updated_at: '',
  evals: [{ input: 'one', metadata: { id: 4, files: ['a.csv'] } }],
  source_kind: 'manual',
  expectations_schema_version: 2,
}
const second = { ...first, id: 'next', name: 'second', evals: [{ input: 'two' }] }
const third = { ...first, id: 'third', name: 'third', evals: [{ input: 'three' }] }
const saved = { ...first, id: 'saved' }
const later = new ApiError(503, 'server_busy', 'internal reason')
const conflict = (latest: string | null) =>
  new ApiError(412, 'stale_version', 'changed', { latest })
const button = (name: string) => screen.getByRole('button', { name })
const nameField = () => screen.getByRole('textbox', { name: '평가 세트 이름' })

async function start(onCheckEdit?: () => Promise<boolean>) {
  const user = userEvent.setup()
  render(<CaseEditor skillId="skill" set={first} onCheckEdit={onCheckEdit} />)
  await user.click(button('평가 세트 수정'))
  await user.type(nameField(), '-draft')
  return user
}

function versioned(id: string, method: 'PUT' | 'DELETE' = 'PUT') {
  return expect.objectContaining({ method, headers: { 'If-Match': '"' + id + '"' } })
}

beforeEach(() => {
  api.mockReset()
})

describe('동시 편집 시 작성한 내용을 보고 나서 최신 버전을 확인한다', () => {
  it('preserves the draft through read failure, compares the visible successor and writes only on confirmation', async () => {
    api
      .mockRejectedValueOnce(conflict(second.id))
      .mockRejectedValueOnce(later)
      .mockResolvedValueOnce([third, second])
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce([saved])
    const user = await start()
    await user.click(button('새 버전 저장'))
    expect(await screen.findByRole('alert')).toHaveTextContent('평가 세트가 변경')
    expect(nameField()).toHaveValue('first-draft')
    expect(button('새 버전 저장')).toBeDisabled()
    await user.click(button('최신 버전 불러오기'))
    expect(await screen.findByRole('alert')).toHaveTextContent('최신 버전을 불러오지 못했어요')
    await user.type(nameField(), '-new')
    await user.click(button('다시 불러오기'))
    const latest = await screen.findByRole('region', { name: '최신 버전' })
    expect(within(latest).getByText('second')).toBeInTheDocument()
    expect(within(latest).getByText('two')).toBeInTheDocument()
    expect(within(latest).queryByText('three')).not.toBeInTheDocument()
    expect(nameField()).toHaveValue('first-draft-new')
    expect(button('새 버전 저장')).toBeDisabled()
    await user.click(button('최신 버전을 확인했어요'))
    expect(api).not.toHaveBeenCalledWith(path + '/next', versioned('next'))
    await user.click(button('새 버전 저장'))
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
    expect(api).toHaveBeenCalledWith(path + '/next', versioned('next'))
    expect(api).toHaveBeenCalledWith(
      path + '/next',
      expect.objectContaining({
        body: JSON.stringify({ name: 'first-draft-new', evals: first.evals }),
      }),
    )
    expect(hasUnsavedOrgDrafts()).toBe(false)
  })

  it('follows a second successor from the original GET, never its archived contents, and requires confirmation on every conflict', async () => {
    const newest = { ...first, id: 'fourth', name: 'fourth', evals: [{ input: 'four' }] }
    const result = { ...first, id: 'final', name: 'first-draft-reviewed' }
    api
      .mockRejectedValueOnce(conflict(second.id))
      .mockResolvedValueOnce([third, saved])
      .mockResolvedValueOnce({ ...first, latest_visible_id: third.id })
      .mockRejectedValueOnce(conflict(newest.id))
      .mockResolvedValueOnce([newest])
      .mockResolvedValueOnce(result)
      .mockResolvedValueOnce([result])
    const user = await start()
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(api).toHaveBeenCalledWith(
      path + '/old',
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    expect(
      within(screen.getByRole('region', { name: '최신 버전' })).getByText('three'),
    ).toBeInTheDocument()
    await user.click(button('최신 버전을 확인했어요'))
    await user.click(button('새 버전 저장'))
    expect(api).toHaveBeenCalledWith(path + '/third', versioned('third'))
    await user.click(button('최신 버전 불러오기'))
    expect(button('새 버전 저장')).toBeDisabled()
    expect(nameField()).toHaveValue('first-draft')
    const latest = screen.getByRole('region', { name: '최신 버전' })
    expect(within(latest).getByText('fourth')).toBeInTheDocument()
    expect(within(latest).getByText('four')).toBeInTheDocument()
    await user.type(nameField(), '-reviewed')
    await user.click(button('최신 버전을 확인했어요'))
    expect(api).not.toHaveBeenCalledWith(path + '/' + newest.id, versioned(newest.id))
    await user.click(button('새 버전 저장'))
    expect(api).toHaveBeenCalledWith(
      path + '/' + newest.id,
      expect.objectContaining({
        method: 'PUT',
        headers: { 'If-Match': '"fourth"' },
        body: JSON.stringify({ name: 'first-draft-reviewed', evals: first.evals }),
      }),
    )
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
    expect(hasUnsavedOrgDrafts()).toBe(false)
  })

  it('does not treat version_required as a conflict or an unrelated 409 as stale_version', async () => {
    api
      .mockRejectedValueOnce(new ApiError(428, 'version_required', 'missing'))
      .mockResolvedValueOnce([first])
      .mockRejectedValueOnce(new ApiError(409, 'evaluation_changed', 'details'))
    const user = await start()
    await user.click(button('새 버전 저장'))
    expect(await screen.findByRole('alert')).toHaveTextContent('버전 정보가 빠졌어요')
    expect(screen.getByRole('alert')).not.toHaveTextContent('평가 세트가 변경')
    await user.click(button('최신 버전 불러오기'))
    await user.click(button('최신 버전을 확인했어요'))
    await user.click(button('새 버전 저장'))
    expect(await screen.findByRole('alert')).toHaveTextContent('평가 세트를 저장하지 못했어요')
    expect(screen.queryByText('최신 버전 불러오기')).not.toBeInTheDocument()
    expect(nameField()).toHaveValue('first-draft')
  })

  it('never targets a hidden set or another set, and creates only after choosing to save as new', async () => {
    api
      .mockRejectedValueOnce(conflict(null))
      .mockResolvedValueOnce([third])
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce([saved])
    const user = await start(async () => true)
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(await screen.findByText(/이 평가 세트는 숨겨졌어요/)).toBeInTheDocument()
    expect(nameField()).toHaveValue('first-draft')
    expect(api).not.toHaveBeenCalledWith(path, expect.objectContaining({ method: 'POST' }))
    await user.click(button('새 평가 세트로 저장'))
    expect(api).toHaveBeenCalledWith(
      path,
      expect.objectContaining({ method: 'POST', headers: undefined }),
    )
    expect(api).not.toHaveBeenCalledWith(path + '/third', versioned('third'))
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
  })

  it('keeps a hidden set draft in create mode after validation fails and rechecks access on retry', async () => {
    const allowed = vi.fn().mockResolvedValue(true)
    api
      .mockRejectedValueOnce(conflict(null))
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new ApiError(422, 'invalid_cases', 'internal failure'))
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce([saved])
    const user = await start(allowed)
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    await user.click(button('새 평가 세트로 저장'))
    expect(await screen.findByRole('alert')).toHaveTextContent('평가 질문과 사용할 스킬')
    expect(nameField()).toHaveValue('first-draft')
    expect(screen.queryByText('새 버전 저장')).not.toBeInTheDocument()
    await user.type(nameField(), '-fixed')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await user.click(button('새 평가 세트로 저장'))
    expect(api).toHaveBeenCalledWith(
      path,
      expect.objectContaining({
        method: 'POST',
        headers: undefined,
        body: JSON.stringify({ name: 'first-draft-fixed', evals: first.evals }),
      }),
    )
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
  })

  it('does not offer a new set until edit access is confirmed, and closes on denial', async () => {
    const access = Promise.withResolvers<boolean>()
    api.mockRejectedValueOnce(conflict(null)).mockResolvedValueOnce([])
    const user = await start(() => access.promise)
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(nameField()).toHaveValue('first-draft')
    expect(screen.queryByText('새 평가 세트로 저장')).not.toBeInTheDocument()
    await act(async () => access.resolve(false))
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(hasUnsavedOrgDrafts()).toBe(false)
    expect(api).not.toHaveBeenCalledWith(path, expect.objectContaining({ method: 'POST' }))
    await user.click(button('평가 세트 수정'))
    expect(nameField()).toHaveValue('first')
  })

  it('rechecks edit access on explicit create and discards the draft on permission loss', async () => {
    let allowed = true
    api.mockRejectedValueOnce(conflict(null)).mockResolvedValueOnce([])
    const user = await start(async () => allowed)
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    allowed = false
    await user.click(button('새 평가 세트로 저장'))
    expect(api).not.toHaveBeenCalledWith(path, expect.objectContaining({ method: 'POST' }))
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(hasUnsavedOrgDrafts()).toBe(false)
  })

  it.each([401, 403, 404])(
    'drops the draft on %s from the edit permission check',
    async (status) => {
      api.mockRejectedValueOnce(conflict(null)).mockResolvedValueOnce([])
      const user = await start(async () => {
        throw new ApiError(status, 'unavailable', 'hidden')
      })
      await user.click(button('새 버전 저장'))
      await user.click(button('최신 버전 불러오기'))
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
      expect(hasUnsavedOrgDrafts()).toBe(false)
      expect(api).not.toHaveBeenCalledWith(path, expect.objectContaining({ method: 'POST' }))
    },
  )

  it('keeps the draft but blocks saving when the editor has no permission checker', async () => {
    api.mockRejectedValueOnce(conflict(null)).mockResolvedValueOnce([])
    const user = await start()
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(screen.getByRole('alert')).toBeVisible()
    expect(nameField()).toHaveValue('first-draft')
    expect(button('새 버전 저장')).toBeDisabled()
    expect(screen.queryByText('새 평가 세트로 저장')).not.toBeInTheDocument()
  })

  it('keeps the draft through temporary access errors and retries only reads until another explicit save', async () => {
    const check = vi
      .fn()
      .mockRejectedValueOnce(later)
      .mockResolvedValueOnce(true)
      .mockRejectedValueOnce(later)
      .mockResolvedValue(true)
    api
      .mockRejectedValueOnce(conflict(null))
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce([saved])
    const user = await start(check)
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(screen.getByRole('alert')).toBeVisible()
    expect(screen.queryByText('새 평가 세트로 저장')).not.toBeInTheDocument()
    await user.click(button('다시 불러오기'))
    await user.click(button('새 평가 세트로 저장'))
    expect(screen.getByRole('alert')).toBeVisible()
    await user.type(nameField(), '-revised')
    await user.click(button('다시 불러오기'))
    expect(nameField()).toHaveValue('first-draft-revised')
    expect(api).not.toHaveBeenCalledWith(path, expect.objectContaining({ method: 'POST' }))
    await user.click(button('새 평가 세트로 저장'))
    expect(api).toHaveBeenCalledWith(
      path,
      expect.objectContaining({
        method: 'POST',
        headers: undefined,
        body: JSON.stringify({ name: 'first-draft-revised', evals: first.evals }),
      }),
    )
  })

  it('does not submit after closing while the final edit check is pending', async () => {
    const access = Promise.withResolvers<boolean>()
    api.mockRejectedValueOnce(conflict(null)).mockResolvedValueOnce([])
    const user = await start(
      vi.fn().mockResolvedValueOnce(true).mockReturnValueOnce(access.promise),
    )
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    await user.click(button('새 평가 세트로 저장'))
    await user.click(button('편집 닫기'))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: '변경 사항 버리기',
      }),
    )
    await act(async () => access.resolve(true))
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(api).not.toHaveBeenCalledWith(path, expect.objectContaining({ method: 'POST' }))
  })

  it('requires fresh evidence when the active list contradicts a hidden successor', async () => {
    api.mockRejectedValueOnce(conflict(null)).mockResolvedValueOnce([first])
    const user = await start()
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(await screen.findByRole('alert')).toHaveTextContent('최신 버전을 불러오지 못했어요')
    expect(button('새 버전 저장')).toBeDisabled()
    expect(screen.queryByText('새 평가 세트로 저장')).not.toBeInTheDocument()
    expect(screen.queryByText('최신 버전을 확인했어요')).not.toBeInTheDocument()
  })

  it('keeps an unresolved successor read-only and does not guess from list position', async () => {
    api
      .mockRejectedValueOnce(conflict(second.id))
      .mockResolvedValueOnce([third])
      .mockResolvedValueOnce(first)
    const user = await start()
    await user.click(button('새 버전 저장'))
    await user.click(button('최신 버전 불러오기'))
    expect(await screen.findByRole('alert')).toHaveTextContent('최신 버전을 불러오지 못했어요')
    expect(button('새 버전 저장')).toBeDisabled()
    expect(screen.queryByText('새 평가 세트로 저장')).not.toBeInTheDocument()
    expect(nameField()).toHaveValue('first-draft')
  })
})

describe('편집 중 요청과 닫기', () => {
  it.each(['POST', 'PUT'] as const)(
    'keeps additions, changes and removals made during a %s through the list refresh',
    async (method) => {
      const user = userEvent.setup()
      const change = Promise.withResolvers<typeof second>()
      const list = Promise.withResolvers<(typeof second)[]>()
      const onSaved = vi.fn()
      const onClose = vi.fn()
      const onReload = vi.fn().mockReturnValueOnce(list.promise).mockResolvedValueOnce([saved])
      api.mockReturnValueOnce(change.promise).mockResolvedValueOnce(saved)
      const evals = [...first.evals, ...third.evals]
      const source = method === 'POST' ? { proposals: evals } : { set: { ...first, evals } }
      render(
        <CaseEditor
          skillId="skill"
          {...source}
          onSaved={onSaved}
          onReload={onReload}
          onClose={onClose}
        />,
      )
      if (method === 'POST') await user.type(nameField(), first.name)
      await user.click(button('새 버전 저장'))
      expect(api).toHaveBeenCalledWith(
        method === 'POST' ? path : path + '/old',
        expect.objectContaining({
          method,
          headers: method === 'POST' ? undefined : { 'If-Match': '"old"' },
          body: JSON.stringify({ name: 'first', evals }),
        }),
      )
      expect(button('새 버전 저장')).toBeDisabled()
      if (method === 'PUT') expect(button('이 평가 세트 숨기기')).toBeDisabled()
      await user.type(nameField(), '-edited')
      await user.type(screen.getByDisplayValue('one'), '-edited')
      await user.click(screen.getAllByRole('button', { name: '질문 삭제' })[1])
      await user.click(button('질문 추가'))
      await user.type(screen.getByRole('textbox', { name: '평가 질문 2' }), 'added')
      await act(async () => change.resolve(second))
      expect(onSaved).toHaveBeenCalledWith(second)
      if (method === 'PUT') await user.type(nameField(), '-late')
      const latestName = method === 'POST' ? 'first-edited' : 'first-edited-late'
      await act(async () => list.resolve([second]))
      expect(onClose).not.toHaveBeenCalled()
      expect(nameField()).toHaveValue(latestName)
      expect(screen.getByText(/추가로 바꾼 내용/)).toBeInTheDocument()
      await user.click(button('새 버전 저장'))
      expect(api).toHaveBeenCalledWith(path + '/next', versioned('next'))
      expect(api).toHaveBeenCalledWith(
        path + '/next',
        expect.objectContaining({
          body: JSON.stringify({
            name: latestName,
            evals: [{ metadata: first.evals[0].metadata, input: 'one-edited' }, { input: 'added' }],
          }),
        }),
      )
      expect(onClose).toHaveBeenCalled()
    },
  )

  it('retries only a failed list read after a successful POST, then edits the returned version', async () => {
    const user = userEvent.setup()
    api
      .mockResolvedValueOnce(second)
      .mockRejectedValueOnce(later)
      .mockResolvedValueOnce([second])
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce([saved])
    render(<CaseEditor skillId="skill" proposals={[{ input: 'suggested' }]} />)
    await user.click(button('제안 검토 및 새 세트로 저장'))
    await user.type(nameField(), 'proposal')
    await user.click(button('새 버전 저장'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '저장했지만 목록을 갱신하지 못했어요',
    )
    expect(button('새 버전 저장')).toBeDisabled()
    await user.type(nameField(), '-extra')
    await user.click(button('다시 불러오기'))
    expect(api).not.toHaveBeenCalledWith(path + '/next', versioned('next'))
    expect(nameField()).toHaveValue('proposal-extra')
    await user.click(button('새 버전 저장'))
    expect(api).toHaveBeenCalledWith(path + '/next', versioned('next'))
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
  })

  it('confirms hiding, sends the exact version, and never repeats a successful DELETE on refresh failure', async () => {
    api.mockResolvedValueOnce(undefined).mockRejectedValueOnce(later).mockResolvedValueOnce([])
    const user = await start()
    await user.click(button('이 평가 세트 숨기기'))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('저장하지 않은 변경 사항을 버리고')
    expect(api).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: '이 평가 세트 숨기기' }))
    expect(api).toHaveBeenCalledWith(path + '/old', versioned('old', 'DELETE'))
    expect(await screen.findByRole('alert')).toHaveTextContent('숨겼지만 목록을 갱신하지 못했어요')
    await user.click(button('다시 불러오기'))
    expect(api).toHaveBeenLastCalledWith(
      path,
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
  })

  it('keeps composition intact and confirms keyboard dismissal after composition', async () => {
    const user = await start()
    const input = nameField()
    fireEvent.compositionStart(input)
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    fireEvent.compositionEnd(input)
    await user.keyboard('{Escape}')
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('저장하지 않은 변경 사항')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(nameField()).toHaveValue('first-draft')
  })

  it('offers cancel before discarding a draft and clears the registered dirty state only on close', async () => {
    const user = await start()
    expect(hasUnsavedOrgDrafts()).toBe(true)
    await user.click(button('편집 닫기'))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: '취소' }),
    )
    expect(nameField()).toHaveValue('first-draft')
    await user.click(button('편집 닫기'))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: '변경 사항 버리기',
      }),
    )
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
    expect(hasUnsavedOrgDrafts()).toBe(false)
    expect(api).not.toHaveBeenCalled()
  })

  it.each([401, 403, 404])(
    'drops the draft on %s while reloading the original set',
    async (status) => {
      api
        .mockRejectedValueOnce(conflict(second.id))
        .mockRejectedValueOnce(new ApiError(status, 'unavailable', 'hidden'))
      const user = await start()
      await user.click(button('새 버전 저장'))
      await user.click(button('최신 버전 불러오기'))
      expect(api).toHaveBeenCalledWith(
        path,
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      )
      await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
      expect(hasUnsavedOrgDrafts()).toBe(false)
    },
  )

  it('ignores a delayed completion after switching skills and aborts the previous request', async () => {
    const change = Promise.withResolvers<typeof second>()
    const savedEvent = vi.fn()
    const closed = vi.fn()
    const user = userEvent.setup()
    api.mockReturnValueOnce(change.promise)
    const view = render(
      <CaseEditor skillId="skill" set={first} onClose={closed} onSaved={savedEvent} />,
    )
    await user.type(nameField(), '-edit')
    await user.click(button('새 버전 저장'))
    const signal = api.mock.calls[0][1]?.signal
    view.rerender(
      <CaseEditor
        skillId="other"
        set={{ ...third, skill_id: 'other' }}
        onClose={closed}
        onSaved={savedEvent}
      />,
    )
    expect(signal?.aborted).toBe(true)
    await act(async () => change.resolve(second))
    expect(nameField()).toHaveValue('third')
    expect(savedEvent).not.toHaveBeenCalled()
    expect(closed).not.toHaveBeenCalled()
  })

  it('uses the English recovery instructions and supports keyboard confirmation', async () => {
    const user = userEvent.setup()
    api.mockRejectedValueOnce(conflict(second.id)).mockResolvedValueOnce([second])
    render(
      <NextIntlClientProvider locale="en" messages={en}>
        <CaseEditor skillId="skill" set={first} onClose={vi.fn()} />
      </NextIntlClientProvider>,
    )
    await user.click(button('Save new version'))
    expect(await screen.findByRole('alert')).toHaveTextContent('Your draft is safe')
    await user.click(button('Load latest version'))
    button('I reviewed the latest version').focus()
    await user.keyboard('{Enter}')
    expect(button('Save new version')).toBeEnabled()
  })
})
