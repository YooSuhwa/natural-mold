import { render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { expect, test, vi } from 'vitest'
import ko from '../../../../messages/ko.json'
import en from '../../../../messages/en.json'
import { MarketplaceDetailCards } from '@/app/marketplace/[item-id]/_components/marketplace-detail-cards'
import type { MarketplaceItem } from '@/lib/types/marketplace'
import { SupportBadge } from '../badges/support-badge'

test.each([
  ['ko', ko],
  ['en', en],
] as const)(
  '%s shows an unknown support level without claiming execution support',
  (locale, messages) => {
    const onError = vi.fn()
    const item = JSON.parse(
      '{"resource_type":"skill","execution_profile":{"support_level":"experimental","future_field":"field value"}}',
    ) as MarketplaceItem
    render(
      <NextIntlClientProvider locale={locale} messages={messages} onError={onError}>
        <SupportBadge profile={item.execution_profile} />
        <MarketplaceDetailCards item={item} versions={[]} />
      </NextIntlClientProvider>,
    )
    expect(onError).not.toHaveBeenCalled()
    expect(screen.getByText('experimental')).toBeVisible()
    expect(screen.getByText('future_field')).toBeVisible()
    expect(screen.getByText('field value')).toBeVisible()
  },
)
