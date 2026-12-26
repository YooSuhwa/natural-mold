import { useState } from 'react'
import { render, screen, userEvent } from '../../test-utils'
import {
  lifecycleDraftFor,
  modelLifecycle,
  ModelLifecycleFields,
} from '@/components/model/model-lifecycle-fields'
import { mockModel } from '../../mocks/fixtures'

const name = '자료 정리 개선형 문서 전용 2028'
const first = { ...mockModel, id: 'one', display_name: name, provider: 'openai' }
const other = { ...mockModel, id: 'two', display_name: name, provider: 'openrouter' }

function ReplacementForm({ saved = '', hidden = false }) {
  const [draft, setDraft] = useState({
    ...lifecycleDraftFor(null),
    retirement: '2080-09-01',
    successor: saved,
  })
  const rows = [{ ...first, is_visible: !hidden }, other]
  const lifecycle = modelLifecycle(undefined, rows, 'chat', draft)
  return <ModelLifecycleFields {...lifecycle.fields} onChange={setDraft} />
}

it('shows the saved replacement and distinguishes identically named models when changing providers', async () => {
  render(<ReplacementForm saved="one" />)
  const successor = screen.getByLabelText('대체 모델')
  expect(successor).toHaveAccessibleDescription(`2080-09-01 → ${name} · openai`)
  await userEvent.selectOptions(successor, 'two')
  expect(successor).toHaveAccessibleDescription(`2080-09-01 → ${name} · openrouter`)
  await userEvent.clear(screen.getByLabelText('종료일'))
  expect(successor).toHaveAccessibleDescription(`${name} · openrouter`)
  await userEvent.selectOptions(successor, '')
  expect(successor).not.toHaveAccessibleDescription()
})

it('does not describe a hidden former successor as available', () => {
  render(<ReplacementForm saved="one" hidden />)
  const successor = screen.getByLabelText('대체 모델')
  expect(successor).not.toHaveAccessibleDescription()
  expect(screen.queryByText(`${name} · openai`)).not.toBeInTheDocument()
})
