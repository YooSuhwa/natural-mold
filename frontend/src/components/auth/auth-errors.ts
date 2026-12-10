import { ApiError } from '@/lib/api/client'

export type AuthErrorScope = 'login' | 'register'

export interface FieldError {
  field: 'email' | 'password' | 'display_name' | 'name' | 'passwordConfirm' | null
  messageKey: string
}

export function mapAuthError(err: unknown, scope: AuthErrorScope): FieldError {
  if (!(err instanceof ApiError)) {
    return { field: null, messageKey: 'auth.errors.network' }
  }

  if (err.status === 422) {
    const msg = err.message.toLowerCase()
    if (msg.includes('password')) {
      return { field: 'password', messageKey: 'auth.register.strength.tooShort' }
    }
    if (msg.includes('email')) {
      return { field: 'email', messageKey: 'auth.errors.invalidEmail' }
    }
    if (msg.includes('name')) {
      return { field: 'display_name', messageKey: 'auth.errors.nameRequired' }
    }
  }

  if (err.code === 'account_mail_unavailable' || err.code === 'account_mail_origin_unset') {
    return { field: null, messageKey: 'auth.signupCode.mailUnavailable' }
  }

  if (err.code === 'sso_required') {
    return { field: null, messageKey: 'auth.errors.ssoRequired' }
  }
  if (err.code === 'sso_signup_blocked') {
    return { field: 'email', messageKey: 'auth.errors.ssoSignupBlocked' }
  }

  switch (err.status) {
    case 401:
      return { field: null, messageKey: 'auth.errors.invalidCredentials' }
    case 403:
      return { field: null, messageKey: 'auth.errors.accountInactive' }
    case 409:
      return scope === 'register'
        ? { field: 'email', messageKey: 'auth.errors.emailTaken' }
        : { field: null, messageKey: 'auth.errors.serverError' }
    case 423:
      return { field: null, messageKey: 'auth.errors.accountLocked' }
    case 429:
      return { field: null, messageKey: 'auth.errors.rateLimit' }
    default:
      if (err.status >= 500) return { field: null, messageKey: 'auth.errors.serverError' }
      return { field: null, messageKey: 'auth.errors.serverError' }
  }
}
