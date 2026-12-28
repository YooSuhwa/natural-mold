import { render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'

import { ApprovalTargetDetails } from '@/components/shared/approval-target-details'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'

describe.each([
  { locale: 'ko', messages: ko },
  { locale: 'en', messages: en },
])('reviewing a changed tool in $locale', ({ locale, messages }) => {
  const labels = messages.chat.approval

  it.each([
    ['arguments_changed', labels.changedArguments],
    ['definition_changed', labels.changedDefinition],
    ['destination_changed', labels.changedDestination],
    ['account_changed', labels.changedAccount],
    ['tier_changed', labels.changedTier],
    ['approval_required', labels.approvalNowRequired],
  ])('explains %s alongside the account and public destination', (reason, notice) => {
    render(
      <NextIntlClientProvider locale={locale} messages={messages} timeZone="UTC">
        <ApprovalTargetDetails
          account_label="Library"
          destination="https://library.example"
          approval_reason={reason}
        />
      </NextIntlClientProvider>,
    )

    expect(screen.getByRole('status')).toHaveTextContent(notice)
    expect(screen.getByText(labels.executionAccount)).toBeVisible()
    expect(screen.getByText('Library')).toBeVisible()
    expect(screen.getByText(labels.targetAddress)).toBeVisible()
    expect(screen.getByText('https://library.example')).toBeVisible()
    expect(document.body).not.toHaveTextContent(reason)
  })

  it('keeps the account visible for an older request with an unknown reason', () => {
    render(
      <NextIntlClientProvider locale={locale} messages={messages} timeZone="UTC">
        <ApprovalTargetDetails account_label="Library" approval_reason="unknown_reason" />
      </NextIntlClientProvider>,
    )

    expect(screen.getByText('Library')).toBeVisible()
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByText(labels.targetAddress)).toBeNull()
    expect(document.body).not.toHaveTextContent('unknown_reason')
  })
})
