import { fireEvent } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { apiFetchText } from '@/lib/api/client'
import type { JsonObject } from '@/lib/types/json'
import { CaseEditor } from '../skill-case-editor'

vi.mock('@/lib/api/client', async (original) => ({
  ...(await original<typeof import('@/lib/api/client')>()),
  apiFetchText: vi.fn(),
}))

const original = {
  id: 'old',
  skill_id: 'skill',
  name: 'sales',
  description: 'Sales evaluation cases',
  created_at: '',
  updated_at: '',
  source_kind: 'manual',
  expectations_schema_version: 2,
}

async function edit(cases: readonly JsonObject[], slug?: string) {
  const user = userEvent.setup()
  const saved = { ...original, id: 'new', evals: cases }
  vi.mocked(apiFetchText)
    .mockResolvedValueOnce(JSON.stringify(saved))
    .mockResolvedValueOnce(JSON.stringify([saved]))
  render(<CaseEditor skillId="skill" slug={slug} set={{ ...original, evals: cases }} />)
  await user.click(screen.getByRole('button', { name: '평가 세트 수정' }))
  return user
}

async function request(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '새 버전 저장' }))
  await waitFor(() =>
    expect(apiFetchText).toHaveBeenCalledWith(
      '/api/skills/skill/evaluations/old',
      expect.objectContaining({
        method: 'PUT',
        headers: { 'If-Match': '"old"' },
      }),
    ),
  )
  const body = vi.mocked(apiFetchText).mock.calls[0][1]?.body
  if (typeof body !== 'string') throw new Error('Expected a JSON body when saving a set.')
  return JSON.parse(body)
}

beforeEach(() => {
  vi.mocked(apiFetchText).mockReset()
})

describe('CaseEditor data round trip', () => {
  it('edits legacy aliases without flattening metadata, changing types or manufacturing goal text', async () => {
    const metadata = {
      id: 8,
      tags: ['sales'],
      files: ['inputs/totals.tsv'],
      checks: [{ type: 'file_exists', path: 'summary.csv' }],
      assertions: ['The amounts add up'],
      acceptable_skills: ['totals'],
      expected_skill: 'sales',
      custom: { nested: [false, 0, null] },
    }
    const untouched = {
      id: 'omitted-skill',
      input: 'Compare',
      expected_behavior: ['read', 'summarize'],
      expected_script: null,
      extensions: { priority: 0, valid: false },
    }
    const user = await edit(
      [
        { prompt: 'Sales', metadata: { ...metadata, question: 'Sales', ground_truth: 'old' } },
        untouched,
        { input: 'Greet me', expected_skill: null, expected: false },
        { input: 'Skip', expected_skill: '', expected: 0 },
      ],
      'sales',
    )
    expect(screen.getByRole('textbox', { name: '평가 질문 1' })).toHaveValue('Sales')
    expect(screen.getByDisplayValue('old')).toBeInTheDocument()
    await user.type(screen.getByDisplayValue('Sales'), ' report')
    await user.type(screen.getByDisplayValue('old'), ' result')
    const toggles = screen.getAllByRole('checkbox')
    expect(toggles[1]).not.toBeChecked()
    expect(toggles[2]).toBeChecked()
    expect(toggles[3]).toBeChecked()
    expect(await request(user)).toEqual({
      name: original.name,
      description: original.description,
      evals: [
        { input: 'Sales report', expected: 'old result', metadata },
        untouched,
        { input: 'Greet me', expected_skill: null, expected: false },
        { input: 'Skip', expected_skill: '', expected: 0 },
      ],
    })
  })

  it('shows JSON fields as JSON and permits partially typed input without submitting a string', async () => {
    const user = await edit([{ input: { year: 2025 }, expected: [1, false] }])
    const input = screen.getByRole('textbox', { name: '평가 질문 1' })
    const expected = screen.getByRole('textbox', { name: '기대하는 답변' })
    expect(input).not.toHaveValue('[object Object]')
    expect(input).toHaveValue(JSON.stringify({ year: 2025 }, null, 2))
    expect(expected).toHaveValue(JSON.stringify([1, false], null, 2))
    fireEvent.change(input, { target: { value: '{"year":' } })
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByRole('button', { name: '새 버전 저장' })).toBeDisabled()
    expect(apiFetchText).not.toHaveBeenCalled()
    fireEvent.change(input, { target: { value: '{"year": 2026}' } })
    fireEvent.change(expected, { target: { value: '[true,0,null]' } })
    expect(await request(user)).toMatchObject({
      evals: [{ input: { year: 2026 }, expected: [true, 0, null] }],
    })
  })

  it('removes nested negative flags when a positive case has no slug', async () => {
    const user = await edit([
      { input: 'Draft', expected_skill: null, metadata: { expected_skill: null, source: 'file' } },
    ])
    await user.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('checkbox')).not.toBeChecked()
    await user.click(screen.getByRole('button', { name: '질문 추가' }))
    await user.type(screen.getByRole('textbox', { name: '평가 질문 2' }), 'Another')
    expect(await request(user)).toEqual({
      name: original.name,
      description: original.description,
      evals: [{ input: 'Draft', metadata: { source: 'file' } }, { input: 'Another' }],
    })
  })
})
