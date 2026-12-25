import { render, screen, userEvent } from '../../../tests/test-utils'
import { ModelSamplingSettings } from './model-sampling-settings'
import { expect, it, vi } from 'vitest'

function view(
  model: React.ComponentProps<typeof ModelSamplingSettings>['model'],
  change = vi.fn(),
  highReasoning = false,
  fallbacks?: React.ComponentProps<typeof ModelSamplingSettings>['fallbacks'],
) {
  return (
    <ModelSamplingSettings
      model={model}
      fallbacks={fallbacks}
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

const ONLY_FALLBACK = '지금 고른 모델은 이 값을 쓰지 않아요. Fallback 모델이 답할 때만 적용돼요.'

function sampler(temperature: boolean, topP: boolean, model_name = 'other') {
  return {
    provider: 'openai_compatible',
    model_name,
    supports_temperature: temperature,
    supports_top_p: topP,
  }
}

it.each([
  { fallbacks: [sampler(true, true)], temperature: 'fallback', topP: 'fallback' },
  {
    fallbacks: [sampler(false, false), sampler(false, true)],
    temperature: 'hidden',
    topP: 'fallback',
  },
  { fallbacks: [sampler(false, false)], temperature: 'hidden', topP: 'hidden' },
  { fallbacks: [undefined], temperature: 'fallback', topP: 'fallback' },
])(
  'offers temperature ($temperature) and Top P ($topP) that only a fallback model takes',
  ({ fallbacks, temperature, topP }) => {
    render(view(sampler(false, false), vi.fn(), false, fallbacks))
    expect(screen.queryByText('Temperature') !== null).toBe(temperature === 'fallback')
    expect(screen.queryByText('Top P') !== null).toBe(topP === 'fallback')
    const explained = [temperature, topP].filter((shown) => shown === 'fallback')
    expect(screen.queryAllByText(ONLY_FALLBACK)).toHaveLength(explained.length)
  },
)

it('does not call a value fallback-only when the main model takes it', () => {
  render(view(sampler(true, true), vi.fn(), false, [sampler(true, true)]))
  expect(screen.getByText('Temperature')).toBeVisible()
  expect(screen.queryByText(ONLY_FALLBACK)).toBeNull()
})

it('offers the values of a fallback model next to the reasoning strength', () => {
  const opus = sampler(false, false, 'claude-opus-5-5')
  render(view(opus, vi.fn(), false, [sampler(true, false)]))
  expect(screen.getByRole('switch')).toBeVisible()
  expect(screen.getByText('Temperature')).toBeVisible()
  expect(screen.getByText(ONLY_FALLBACK)).toBeVisible()
  expect(screen.queryByText('Top P')).toBeNull()
})
