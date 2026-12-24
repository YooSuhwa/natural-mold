import { render, screen, userEvent } from '../../../tests/test-utils'
import { ModelSamplingSettings } from './model-sampling-settings'
import { expect, it, vi } from 'vitest'

function view(
  model: React.ComponentProps<typeof ModelSamplingSettings>['model'],
  change = vi.fn(),
  highReasoning = false,
) {
  return (
    <ModelSamplingSettings
      model={model}
      highReasoning={highReasoning}
      onHighReasoningChange={change}
      temperature="Temperature"
      topP={<p>Top P</p>}
    />
  )
}

it('offers the reasoning strength of the model that has one, independently of its name', async () => {
  const change = vi.fn()
  const opus = {
    provider: 'openai_compatible',
    model_name: 'claude-opus-5-5',
    supports_temperature: false,
    supports_top_p: false,
  }
  const user = userEvent.setup()
  const ui = render(view(opus, change))
  const toggle = screen.getByRole('switch', { name: '높은 추론 강도 (High)' })
  expect(toggle).not.toBeChecked()
  expect(screen.queryByText('Temperature')).toBeNull()
  expect(screen.queryByText('Top P')).toBeNull()
  await user.click(toggle)
  expect(change).toHaveBeenCalledWith(true, expect.anything())
  ui.rerender(view(opus, change, true))
  expect(toggle).toBeChecked()
})

it.each([
  [true, true],
  [false, true],
  [true, false],
  [false, false],
])('offers temperature: %s and Top P: %s as the model takes them', (temperature, topP) => {
  render(
    view({
      provider: 'openai',
      model_name: 'other',
      supports_temperature: temperature,
      supports_top_p: topP,
    }),
  )
  expect(screen.queryByRole('switch')).toBeNull()
  expect(screen.queryByText('Temperature') !== null).toBe(temperature)
  expect(screen.queryByText('Top P') !== null).toBe(topP)
})

it('keeps the sampling settings when the model is not in the loaded list', () => {
  render(view(undefined))
  expect(screen.getByText('Temperature')).toBeVisible()
  expect(screen.getByText('Top P')).toBeVisible()
})
