import { render, screen, userEvent } from '../../../tests/test-utils'
import { ModelSamplingSettings } from './model-sampling-settings'
import { expect, it, vi } from 'vitest'

it('offers only the effort mapped by the selected transport, independently of the display name', async () => {
  const change = vi.fn()
  function view(provider: string, model_name: string, highReasoning = false) {
    return (
      <ModelSamplingSettings
        model={{ provider, model_name }}
        highReasoning={highReasoning}
        onHighReasoningChange={change}
      >
        Temperature
      </ModelSamplingSettings>
    )
  }
  const user = userEvent.setup()
  const ui = render(view('openai_compatible', 'claude-opus-5-5'))
  const toggle = screen.getByRole('switch', { name: '높은 추론 강도 (High)' })
  expect(toggle).not.toBeChecked()
  expect(screen.queryByText('Temperature')).toBeNull()
  await user.click(toggle)
  expect(change).toHaveBeenCalledWith(true, expect.anything())
  ui.rerender(view('openai_compatible', 'claude-opus-5-5', true))
  expect(toggle).toBeChecked()
  for (const [provider, model] of [
    ['anthropic', 'claude-opus-5-5'],
    ['openai_compatible', 'other'],
  ]) {
    ui.rerender(view(provider, model))
    expect(screen.queryByRole('switch')).toBeNull()
    expect(screen.getByText('Temperature')).toBeVisible()
  }
})
