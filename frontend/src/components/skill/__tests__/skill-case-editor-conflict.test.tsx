import { test, expect, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { apiFetch, ApiError } from '@/lib/api/client'
import { CaseEditor } from '../skill-case-editor'

vi.mock('@/lib/api/client', async (original) => ({
  ...(await original<typeof import('@/lib/api/client')>()),
  apiFetch: vi.fn(),
}))

test('동시 편집 시 작성한 내용을 보고 나서 최신 목록으로 돌아간다', async () => {
  const user = userEvent.setup()
  const saved = {
    id: 'old',
    skill_id: 'skill',
    name: 'first',
    created_at: '',
    updated_at: '',
    evals: [{ input: 'one' }],
    source_kind: 'manual',
    expectations_schema_version: 2,
  }
  vi.mocked(apiFetch).mockRejectedValueOnce(new ApiError(412, 'stale_version', 'changed'))
  render(<CaseEditor skillId="skill" set={saved} />)
  await user.click(screen.getByRole('button', { name: '평가 셋 수정' }))
  const draft = screen.getByRole('textbox', { name: '평가 셋 이름' })
  await user.type(draft, '-draft')
  await user.click(screen.getByRole('button', { name: '새 버전 저장' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('평가 셋이 변경')
  expect(draft).toHaveValue('first-draft')
  await user.click(screen.getByRole('button', { name: '편집을 닫고 최신 목록 보기' }))
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(apiFetch).toHaveBeenCalledTimes(1)
})
