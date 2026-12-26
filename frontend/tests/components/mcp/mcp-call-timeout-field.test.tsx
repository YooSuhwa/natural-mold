import { render, screen, userEvent } from '../../test-utils'
import { McpCallTimeoutField } from '@/app/mcp-servers/_components/mcp-call-timeout-field'

function show(value: number | null) {
  const onSave = vi.fn()
  render(<McpCallTimeoutField id="limit" value={value} pending={false} onSave={onSave} />)
  return {
    onSave,
    input: screen.getByLabelText('도구 응답 제한 시간(초)'),
    save: screen.getByRole('button', { name: '응답 제한 시간 저장' }),
  }
}

describe('MCP call limit', () => {
  it('saves a number of seconds', async () => {
    const { input, save, onSave } = show(null)
    expect(save).toBeDisabled()
    await userEvent.type(input, '90')
    await userEvent.click(save)
    expect(onSave).toHaveBeenCalledWith(90)
  })

  it('goes back to the default when it is emptied', async () => {
    const { input, save, onSave } = show(90)
    await userEvent.clear(input)
    await userEvent.click(save)
    expect(onSave).toHaveBeenCalledWith(null)
  })

  it.each(['0', '301', '1.5', 'soon'])('refuses %s and says what is allowed', async (text) => {
    const { input, save } = show(90)
    await userEvent.clear(input)
    await userEvent.type(input, text)
    expect(save).toBeDisabled()
    expect(input).toHaveAccessibleDescription('1부터 300까지의 정수를 입력해 주세요.')
  })
})
