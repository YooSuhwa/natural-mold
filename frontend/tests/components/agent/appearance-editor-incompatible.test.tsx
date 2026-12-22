import { useState } from 'react'
import { render, screen, userEvent } from '../../test-utils'
import type { Appearance } from '@moldy/moldy-character/appearance'

vi.mock('@moldy/moldy-character/catalog.generated', async (load) => ({
  ...(await load<typeof import('@moldy/moldy-character/catalog.generated')>()),
  INCOMPATIBLE: { 'head/crown': ['face/glasses'], 'face/glasses': ['head/crown'] },
}))
const { AppearanceEditorPanel } = await import('@/components/agent/appearance-editor-panel')

const LOOK: Appearance = {
  tint: '#5b8def',
  shape: 'normal',
  top: 'none',
  head: 'beret',
  face: 'glasses',
  neck: 'none',
  hand: 'none',
}

const choices = (name: string) =>
  [...screen.getByRole<HTMLSelectElement>('combobox', { name }).options].map((option) => option.value)

function SettingsPanel() {
  const [look, setLook] = useState(LOOK)
  return <AppearanceEditorPanel appearance={look} onChange={(next) => next && setLook(next)} />
}

async function expectPairHidden(user: ReturnType<typeof userEvent.setup>) {
  expect(choices('모자')).not.toContain('crown')
  expect(choices('모자')).toContain('chef')
  await user.selectOptions(screen.getByRole('combobox', { name: '얼굴 소품' }), 'monocle')
  expect(choices('모자')).toContain('crown')
  await user.selectOptions(screen.getByRole('combobox', { name: '모자' }), 'crown')
  expect(choices('얼굴 소품')).not.toContain('glasses')
  expect(choices('얼굴 소품')).toContain('sunglasses')
}

describe('appearance pickers with items that cannot be worn together', () => {
  it('hides the other item of the pair in the settings appearance panel', async () => {
    render(<SettingsPanel />)
    await expectPairHidden(userEvent.setup())
  })
})
