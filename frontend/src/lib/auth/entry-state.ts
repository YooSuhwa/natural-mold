import type { SignupChallenge } from '@/lib/types/user'

const signupState = 'moldy.signup-verification'
export function restoreChallenge(): SignupChallenge | null {
  if (typeof window === 'undefined') return null
  try {
    const stored = JSON.parse(sessionStorage.getItem(signupState) ?? 'null')
    if (
      typeof stored?.challenge_id === 'string' &&
      typeof stored.resend_after === 'string' &&
      typeof stored.expires_at === 'string'
    )
      return stored as SignupChallenge
  } catch {
    return null
  }
  return null
}

export function storeChallenge(challenge: SignupChallenge | null) {
  try {
    if (challenge) sessionStorage.setItem(signupState, JSON.stringify(challenge))
    else sessionStorage.removeItem(signupState)
  } catch {
    return
  }
}

const recoveryEmail = 'moldy.recovery-email'

export function rememberRecoveryEmail(email: string) {
  try {
    if (email) sessionStorage.setItem(recoveryEmail, email)
  } catch {
    return
  }
}

export function takeRecoveryEmail(): string | null {
  try {
    const email = sessionStorage.getItem(recoveryEmail)
    sessionStorage.removeItem(recoveryEmail)
    return email
  } catch {
    return null
  }
}
