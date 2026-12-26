import { act, fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { NextIntlClientProvider } from 'next-intl'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import en from '../../../../messages/en.json'
import ko from '../../../../messages/ko.json'
import { server } from '../../../../tests/setup'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { hasUnsavedOrgDrafts } from '@/lib/org-scope/unsaved-drafts'
import { CaseEditor } from '../skill-case-editor'
import { base, evaluationSet, prepare } from './agent-evaluation-fixtures'

const endpoint = base + '/set'
const internal = 'untranslated server information'
const reject = (status: number, code: string) =>
  HttpResponse.json(
    {
      error: {
        code,
        message: internal,
        details: [{ type: 'skill_eval_case_too_large', msg: internal }],
      },
    },
    { status },
  )
const field = (name: string) => screen.getByRole('textbox', { name })
const button = (name: string) => screen.getByRole('button', { name })
const original = { ...evaluationSet, evals: [{ input: 'hello', expected: 'world' }] }

beforeEach(prepare)

describe.each(['ko', 'en'] as const)('%s evaluation set save errors', (locale) => {
  const messages = locale === 'ko' ? ko : en
  const t = messages.skill.intake
  const editor = t.caseEditor
  async function open() {
    const user = userEvent.setup()
    render(
      <NextIntlClientProvider locale={locale} messages={messages}>
        <CaseEditor skillId="skill" set={original} />
      </NextIntlClientProvider>,
    )
    await user.click(button(t.edit))
    return user
  }

  it.each(['save', 'hide', 'typing', 'retained', 'other'] as const)(
    'shows a rejection at the failed action without moving focus from other controls (%s)',
    async (action) => {
      const pending = Promise.withResolvers<Response>()
      server.use(
        http.put(endpoint, () => pending.promise),
        http.delete(endpoint, () => pending.promise),
      )
      const user = await open()
      const input = field(t.input + ' 1')
      const next = field(t.expected)
      const trigger = button(action === 'hide' ? t.hide : t.save)
      if (action === 'hide') {
        await user.click(trigger)
        await user.click(
          within(await screen.findByRole('alertdialog')).getByRole('button', { name: t.hide }),
        )
      } else {
        fireEvent.change(input, { target: { value: '가'.repeat(5461) } })
        trigger.focus()
        await user.keyboard('{Enter}')
      }
      await waitFor(() => expect(trigger).toBeDisabled())
      if (action === 'retained') {
        expect(trigger).toHaveFocus()
      } else if (action === 'other') {
        button(t.addCase).focus()
        expect(button(t.addCase)).toHaveFocus()
      } else if (action === 'typing') {
        await user.type(next, '-more')
        expect(next).toHaveFocus()
      } else {
        trigger.blur()
        expect(document.body).toHaveFocus()
      }
      const scroll = vi.spyOn(HTMLParagraphElement.prototype, 'scrollIntoView')
      try {
        await act(async () => pending.resolve(reject(422, 'VALIDATION_ERROR')))
        const notice = await screen.findByRole('alert')
        if (action === 'typing' || action === 'other')
          expect(scroll.mock.contexts).not.toContain(notice)
        else {
          expect(scroll.mock.contexts).toContain(notice)
          expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ block: 'nearest' }))
        }
      } finally {
        scroll.mockRestore()
      }
      const message = screen.getByRole('alert')
      expect(message).toHaveTextContent(action === 'hide' ? editor.hideFailed : editor.caseTooLarge)
      if (action === 'other') {
        expect(button(t.addCase)).toHaveFocus()
      } else if (action === 'typing') {
        expect(next).toHaveValue('world-more')
        expect(next).toHaveFocus()
        await user.keyboard('!')
        expect(next).toHaveValue('world-more!')
        expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      } else {
        await waitFor(() => expect(message).toHaveFocus())
        await user.tab()
        expect(field(t.name)).toHaveFocus()
      }
    },
  )

  it('keeps the oversized draft editable after a 422 and saves the correction only on request', async () => {
    const large = '가'.repeat(5461)
    const corrected = vi.fn()
    server.use(
      http.put(endpoint, async ({ request }) => {
        const body = await request.text()
        if (body.includes(large)) return reject(422, 'VALIDATION_ERROR')
        corrected(JSON.parse(body))
        return HttpResponse.json({ ...original, id: 'new' }, { status: 201 })
      }),
    )
    const user = await open()
    const input = field(t.input + ' 1')
    fireEvent.change(input, { target: { value: large } })
    await user.click(button(t.save))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(editor.caseTooLarge)
    expect(alert).not.toHaveTextContent(t.failure)
    expect(document.body).not.toHaveTextContent(internal)
    expect(input).toHaveValue(large)
    expect(input).toBeEnabled()
    expect(button(t.save)).toBeEnabled()
    expect(hasUnsavedOrgDrafts()).toBe(true)
    fireEvent.change(input, { target: { value: 'fixed' } })
    expect(alert).not.toBeInTheDocument()
    expect(corrected).not.toHaveBeenCalled()
    await user.click(button(t.save))
    await waitFor(() => expect(input).not.toBeInTheDocument())
    expect(corrected).toHaveBeenCalledWith({
      name: original.name,
      evals: [{ input: 'fixed', expected: 'world' }],
    })
    expect(hasUnsavedOrgDrafts()).toBe(false)
  })

  it.each([
    [422, 'invalid_cases', 'invalidCases'],
    [422, 'VALIDATION_ERROR', 'invalidSet'],
    [422, 'unknown', 'invalidSet'],
    [422, 'stale_version', 'invalidSet'],
    [409, 'version_required', 'saveFailed'],
    [503, 'unknown', 'saveFailed'],
  ] as const)(
    'explains %s %s while retaining the name and current version',
    async (status, code, key) => {
      server.use(http.put(endpoint, () => reject(status, code)))
      const user = await open()
      await user.type(field(t.name), '-edited')
      await user.click(button(t.save))
      expect(await screen.findByRole('alert')).toHaveTextContent(editor[key])
      expect(document.body).not.toHaveTextContent(internal)
      expect(field(t.name)).toHaveValue(original.name + '-edited')
      expect(button(t.save)).toBeEnabled()
      expect(screen.queryByText(t.reloadSets)).not.toBeInTheDocument()
    },
  )

  it('does not label a rejected hide operation as a save or validation failure', async () => {
    server.use(http.delete(endpoint, () => reject(422, 'VALIDATION_ERROR')))
    const user = await open()
    await user.click(button(t.hide))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: t.hide }),
    )
    expect(await screen.findByRole('alert')).toHaveTextContent(editor.hideFailed)
    expect(field(t.name)).toHaveValue(original.name)
  })
})

it.each([
  ['a field at its exact limit', { input: 'x'.repeat(16_382) }, 'invalidSet'],
  ['an oversized legacy prompt', { prompt: 'x'.repeat(16_383) }, 'caseTooLarge'],
  ['a question in metadata', { metadata: { question: '가'.repeat(5461) } }, 'caseTooLarge'],
  [
    'a nested answer at its exact limit',
    { input: 'a', metadata: { ground_truth: 'x'.repeat(16_382) } },
    'invalidSet',
  ],
  [
    'a structured answer in metadata',
    { input: 'a', metadata: { expected_output: { text: '가'.repeat(5461) } } },
    'caseTooLarge',
  ],
  [
    'a second answer alias hidden by the displayed value',
    { input: 'a', expected: 'b', metadata: { ground_truth: '가'.repeat(5461) } },
    'caseTooLarge',
  ],
  [
    'encoded newlines in an expected answer',
    { input: 'a', expected: '\n'.repeat(8192) },
    'caseTooLarge',
  ],
  ['a case at its exact limit', { input: 'a', metadata: 'x'.repeat(32_741) }, 'invalidSet'],
  [
    'an oversized case including metadata',
    { input: 'a', metadata: 'x'.repeat(32_742) },
    'caseTooLarge',
  ],
] as const)('uses the submitted JSON byte size for %s', async (_label, row, expected) => {
  server.use(http.put(endpoint, () => reject(422, 'VALIDATION_ERROR')))
  const t = ko.skill.intake
  const user = userEvent.setup()
  render(<CaseEditor skillId="skill" set={{ ...original, evals: [row] }} />)
  await user.click(button(t.edit))
  await user.click(button(t.save))
  expect(await screen.findByRole('alert')).toHaveTextContent(t.caseEditor[expected])
})

it.each([401, 403, 404])(
  'clears a draft when saving loses access with status %s',
  async (status) => {
    server.use(http.put(endpoint, () => reject(status, 'unavailable')))
    const t = ko.skill.intake
    const user = userEvent.setup()
    render(<CaseEditor skillId="skill" set={original} />)
    await user.click(button(t.edit))
    await user.type(field(t.name), '-private')
    await user.click(button(t.save))
    await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument())
    expect(hasUnsavedOrgDrafts()).toBe(false)
    expect(document.body).not.toHaveTextContent(internal)
  },
)
