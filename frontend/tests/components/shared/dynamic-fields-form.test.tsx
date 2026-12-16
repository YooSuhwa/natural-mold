import { describe, expect, it } from 'vitest'
import { render as rtlRender } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'

import { DynamicFieldsForm } from '@/components/shared/dynamic-fields-form'
import type { FieldDef } from '@/lib/types/credential'
import enMessages from '../../../messages/en.json'
import { render, screen, userEvent } from '../../test-utils'

const secretField: FieldDef = {
  name: 'api_key',
  display_name: 'API key',
  kind: 'password',
  required: true,
}

function noop() {}

describe('DynamicFieldsForm secret reveal toggle', () => {
  it('names the toggle in Korean and swaps the name when the value is shown', async () => {
    const user = userEvent.setup()
    render(
      <DynamicFieldsForm fields={[secretField]} value={{ api_key: 'sk-test' }} onChange={noop} />,
    )

    const input = screen.getByLabelText(/API key/)
    expect(input).toHaveAttribute('type', 'password')
    expect(screen.queryByRole('button', { name: 'Reveal value' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '값 보기' }))

    expect(input).toHaveAttribute('type', 'text')
    expect(screen.getByRole('button', { name: '값 숨기기' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '값 보기' })).not.toBeInTheDocument()
  })

  it('uses the English catalog when the locale is English', async () => {
    const user = userEvent.setup()
    rtlRender(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <DynamicFieldsForm fields={[secretField]} value={{ api_key: 'sk-test' }} onChange={noop} />
      </NextIntlClientProvider>,
    )

    await user.click(screen.getByRole('button', { name: 'Show value' }))

    expect(screen.getByRole('button', { name: 'Hide value' })).toBeInTheDocument()
  })
})
