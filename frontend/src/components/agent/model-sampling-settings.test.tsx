import { render, screen, userEvent } from '../../../tests/test-utils'
import { ModelSamplingSettings } from './model-sampling-settings'
import { expect, it, vi } from 'vitest'

it('offers only what the selected model takes, independently of the display name', async () => {
  const change = vi.fn()
  function view(
    provider: string,
    model_name: string,
    supports_sampling: boolean,
    highReasoning = false,
  ) {
    return (
      <ModelSamplingSettings
        model={{ provider, model_name, supports_sampling }}
        highReasoning={highReasoning}
        onHighReasoningChange={change}
      >
        Temperature
      </ModelSamplingSettings>
    )
  }
  const user = userEvent.setup()
  const ui = render(view('openai_compatible', 'claude-opus-5-5', false))
  const toggle = screen.getByRole('switch', { name: '높은 추론 강도 (High)' })
  expect(toggle).not.toBeChecked()
  expect(screen.queryByText('Temperature')).toBeNull()
  await user.click(toggle)
  expect(change).toHaveBeenCalledWith(true, expect.anything())
  ui.rerender(view('openai_compatible', 'claude-opus-5-5', false, true))
  expect(toggle).toBeChecked()
  for (const provider of ['anthropic', 'openai_compatible', 'openrouter']) {
    ui.rerender(view(provider, 'other', false))
    expect(screen.queryByRole('switch')).toBeNull()
    expect(screen.queryByText('Temperature')).toBeNull()
    ui.rerender(view(provider, 'other', true))
    expect(screen.queryByRole('switch')).toBeNull()
    expect(screen.getByText('Temperature')).toBeVisible()
  }
})

it('keeps the sampling settings when the model is not in the loaded list', () => {
  render(
    <ModelSamplingSettings model={undefined} highReasoning={false} onHighReasoningChange={vi.fn()}>
      Temperature
    </ModelSamplingSettings>,
  )
  expect(screen.getByText('Temperature')).toBeVisible()
})
