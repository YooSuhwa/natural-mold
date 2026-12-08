import { render, screen } from '@testing-library/react'
import { useQueryClient } from '@tanstack/react-query'
import { vi } from 'vitest'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
}))

import { QueryProvider } from '@/lib/providers/query-provider'

function TestChild() {
  const queryClient = useQueryClient()
  return <div>QC exists: {queryClient ? 'yes' : 'no'}</div>
}

describe('QueryProvider', () => {
  it('provides a QueryClient to children', () => {
    render(
      <QueryProvider>
        <TestChild />
      </QueryProvider>,
    )
    expect(screen.getByText('QC exists: yes')).toBeInTheDocument()
  })

  it('renders children correctly', () => {
    render(
      <QueryProvider>
        <div>Hello</div>
      </QueryProvider>,
    )
    expect(screen.getByText('Hello')).toBeInTheDocument()
  })
})
