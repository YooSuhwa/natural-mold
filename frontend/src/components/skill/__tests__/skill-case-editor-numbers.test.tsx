import { fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { server } from '../../../../tests/setup'
import { screen } from '../../../../tests/test-utils'
import { base, evaluationSet, intake, openTab, prepare } from './agent-evaluation-fixtures'

vi.mock('../skill-feedback-card', () => ({ SkillFeedbackCard: () => null }))
vi.mock('../skill-usage-summary-card', () => ({ SkillUsageSummaryCard: () => null }))

const original =
  '{"id":9007199254740993,"input":"Sales","expected":1.0,"metadata":{"custom":[false,1,1.0,9007199254740995,"1.0"]}}'

function setJson(id: string, cases: string, name = evaluationSet.name) {
  return JSON.stringify({ ...evaluationSet, id, name, evals: null }).replace(
    '"evals":null',
    '"evals":' + cases,
  )
}

async function openEditor(cases: string, revised = cases) {
  let item = setJson('set', cases)
  let sent = ''
  server.use(
    http.get(base, () => new HttpResponse('[' + item + ']')),
    http.put(base + '/set', async ({ request }) => {
      sent = await request.text()
      item = setJson('next', revised, JSON.parse(sent).name)
      return new HttpResponse(item, { status: 201 })
    }),
  )
  const { user } = openTab()
  await user.click(await screen.findByRole('button', { name: intake.edit }))
  const button = screen.getByRole('button', { name: intake.save })
  async function save() {
    await user.click(button)
    await screen.findByTestId('evaluation-set-next')
    return sent
  }
  return { button, save }
}

describe('editing saved evaluation cases', () => {
  beforeEach(prepare)

  it('keeps integer IDs and decimal values unchanged when renaming a set', async () => {
    const cases = '[' + original + ']'
    const { save } = await openEditor(cases)
    fireEvent.change(screen.getByRole('textbox', { name: intake.name }), {
      target: { value: 'Revised' },
    })
    expect(await save()).toBe('{"name":"Revised","evals":' + cases + '}')
  })

  it('keeps exact numbers in other rows and inside a structured field after a partial edit', async () => {
    const input = '{"year":2025,"weight":1.0,"remote_id":9007199254740997}'
    const extra =
      '{"external_id":9007199254740999,"flags":[-0.0,0,1.25e-6],"isLosslessNumber":true}'
    const cases = '[' + original + ',{"input":' + input + ',"metadata":' + extra + '}]'
    const { button, save } = await openEditor(cases, cases.replace('2025', '2026'))
    const field = screen.getByRole('textbox', { name: intake.input + ' 2' })
    expect(field).toHaveValue(
      '{\n  "year": 2025,\n  "weight": 1.0,\n  "remote_id": 9007199254740997\n}',
    )
    fireEvent.change(field, { target: { value: '{"year":' } })
    expect(button).toBeDisabled()
    const revised = input.replace('2025', '2026')
    fireEvent.change(field, { target: { value: revised } })
    const sent = await save()
    expect(sent).toContain(original)
    expect(sent).toContain(extra)
    expect(sent).toContain(revised)
  })

  it('accepts a new numeric answer but still rejects an object in a numeric field', async () => {
    const cases = '[' + original + ']'
    const { button, save } = await openEditor(
      cases,
      cases.replace('"expected":1.0', '"expected":2'),
    )
    const field = screen.getByRole('textbox', { name: intake.expected })
    expect(field).toHaveValue('1.0')
    fireEvent.change(field, { target: { value: '{"value":2}' } })
    expect(button).toBeDisabled()
    fireEvent.change(field, { target: { value: '2' } })
    expect(await save()).toContain('"expected":2')
  })
})
