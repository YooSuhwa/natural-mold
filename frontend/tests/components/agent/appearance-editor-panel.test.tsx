import { render, screen, userEvent } from '../../test-utils'
import { defaultAppearance, tints } from '@moldy/moldy-character/appearance'
import { itemsFor } from '@moldy/moldy-character/catalog'
import { AppearanceEditorPanel } from '@/components/agent/appearance-editor-panel'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'

describe('AppearanceEditorPanel body colors', () => {
  it('names every preset color in both languages', () => {
    for (const messages of [ko, en]) {
      const names = messages.agent.settings.appearance.tintNames as Record<string, string>
      expect(Object.keys(names).sort()).toEqual(tints.map((color) => color.slice(1)).sort())
      for (const name of Object.values(names)) expect(name).not.toMatch(/#|[0-9a-f]{6}/i)
    }
  })

  it('names every catalog item with its catalog name in both languages', () => {
    for (const [language, messages] of [['ko', ko], ['en', en]] as const) {
      const names = messages.agent.settings.appearance.items as Record<string, Record<string, string>>
      for (const slot of ['top', 'head', 'face', 'neck', 'hand'] as const)
        for (const item of itemsFor(slot, { includeHidden: true })) expect(names[slot][item.id]).toBe(item[language])
    }
  })

  it('reads each swatch by its color name and picks that color', async () => {
    const onChange = vi.fn()
    const look = { ...defaultAppearance('agent-a'), tint: '#5fd6b4' }
    render(<AppearanceEditorPanel appearance={look} onChange={onChange} />)
    const group = screen.getByRole('group', { name: '몸 색 고르기' })
    const swatches = group.querySelectorAll('button[aria-pressed]')
    expect(swatches).toHaveLength(tints.length)
    for (const swatch of swatches) expect(swatch.getAttribute('aria-label')).not.toContain('#')
    expect(screen.getByRole('button', { name: '민트 선택' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await userEvent.setup().click(screen.getByRole('button', { name: '하늘 선택' }))
    expect(onChange).toHaveBeenCalledWith({ ...look, tint: '#7cbcf0' })
  })
})
