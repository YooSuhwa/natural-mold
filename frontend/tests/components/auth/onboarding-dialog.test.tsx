import { render, screen } from '../../test-utils'
import { OnboardingDialog } from '@/components/auth/OnboardingDialog'

const credentials = vi.fn()
vi.mock('@/lib/auth/session', () => ({
  useSession: () => ({ data: { id: 'demo', created_at: new Date().toISOString() } }),
}))
vi.mock('@/lib/hooks/use-credentials', () => ({
  useCredentials: () => credentials(),
}))

describe('new user credential onboarding', () => {
  it('does not ask a new user with an active compatible provider to register another key', () => {
    credentials.mockReturnValue({
      isSuccess: true,
      data: [{ definition_key: 'openai_compatible', status: 'active' }],
    })
    render(<OnboardingDialog />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('waits for the credential list before offering setup', () => {
    credentials.mockReturnValue({ isSuccess: false })
    const { rerender } = render(<OnboardingDialog />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    credentials.mockReturnValue({
      isSuccess: true,
      data: [{ definition_key: 'openai', status: 'disabled' }],
    })
    rerender(<OnboardingDialog />)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})
