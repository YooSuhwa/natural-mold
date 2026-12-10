import type { SignupChallenge } from '@/lib/types/user'

type StoredSignupChallenge = SignupChallenge & { email?: string }

const signupState = 'moldy.signup-verification'
export function restoreChallenge(): StoredSignupChallenge | null {
  if (typeof window === 'undefined') return null
  try {
    const stored = JSON.parse(sessionStorage.getItem(signupState) ?? 'null')
    if (
      typeof stored?.challenge_id === 'string' &&
      typeof stored.resend_after === 'string' &&
      typeof stored.expires_at === 'string'
    ) {
      const { challenge_id, resend_after, expires_at, email } = stored
      return {
        challenge_id,
        resend_after,
        expires_at,
        email: typeof email === 'string' ? email : undefined,
      }
    }
  } catch {
    return null
  }
  return null
}

export function storeChallenge(challenge: StoredSignupChallenge | null) {
  try {
    if (challenge) {
      const { challenge_id, resend_after, expires_at, email } = challenge
      sessionStorage.setItem(
        signupState,
        JSON.stringify({ challenge_id, resend_after, expires_at, email }),
      )
    } else {
      sessionStorage.removeItem(signupState)
    }
  } catch {
    return
  }
}

const recoveryEmail = 'moldy.recovery-email'

export function rememberRecoveryEmail(email: string) {
  try {
    if (email) sessionStorage.setItem(recoveryEmail, email)
    else sessionStorage.removeItem(recoveryEmail)
  } catch {
    return
  }
}

export function readRecoveryEmail(): string | null {
  try {
    return sessionStorage.getItem(recoveryEmail)
  } catch {
    return null
  }
}
