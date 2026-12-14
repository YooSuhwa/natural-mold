'use client'

import { notifyAccessChange } from '@moldy/room-client/access-change'
import { clearDocumentHandoffs, clearOrgScopedStorage } from '@/lib/org-scope/org-scoped-storage'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { forgetLogin, logoutDestination } from '@/lib/api/logout'
import { ApiError } from '@/lib/api/client'
import type { User } from '@/lib/types/user'
import { useRouter } from 'next/navigation'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { authApi, type LoginPayload, type RegisterPayload } from '@/lib/api/auth'
import { resetRefreshBackoff, resetSessionExpiredFlag } from '@/lib/api/client'
import { csrfStore } from '@/lib/auth/csrf'
import { finishOfficeLogin, officeReturnPath, rememberOfficeReturn } from '@/lib/auth/office-return'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { resetAuthOneShotFlags } from '@/lib/auth/session-flags'
import type { AuthResponse } from '@/lib/types/user'

export function isSafeCallback(url: string | null | undefined): url is string {
  if (
    !url ||
    !url.startsWith('/') ||
    url.startsWith('//') ||
    url.includes('\\') ||
    /[\r\n\t]/.test(url)
  )
    return false
  if (url.startsWith('/office/')) return officeReturnPath(url) !== null
  return true
}

export function persistAuth(res: AuthResponse, queryClient: ReturnType<typeof useQueryClient>) {
  if (typeof window !== 'undefined') window.dispatchEvent(new Event('moldy-login-success'))
  forgetLogin()
  clearDocumentHandoffs()
  notifyAccessChange()
  queryClient.clear()
  csrfStore.set(res.csrf_token)
  resetRefreshBackoff()
  resetSessionExpiredFlag()
  queryClient.setQueryData(SESSION_QUERY_KEY, res.user)
  queryClient.invalidateQueries({ queryKey: SESSION_QUERY_KEY })
}

export function useLogin() {
  const router = useRouter()
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (payload: LoginPayload) => authApi.login(payload),
    onSuccess: (res) => {
      persistAuth(res, queryClient)
      if (finishOfficeLogin()) return
      const params =
        typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null
      const callback = params?.get('callbackUrl')
      router.push(isSafeCallback(callback) ? callback : '/')
    },
  })
}

export function useRegister() {
  const router = useRouter()
  const queryClient = useQueryClient()

  function finishSignup(res: AuthResponse) {
    persistAuth(res, queryClient)
    resetAuthOneShotFlags()
    if (!finishOfficeLogin()) router.push('/')
  }

  const register = useMutation({
    mutationFn: (payload: RegisterPayload) => authApi.register(payload),
    gcTime: 0,
    onSuccess: (res) => {
      if ('user' in res) finishSignup(res)
    },
  })
  const confirm = useMutation({
    mutationFn: ({ challengeId, code }: { challengeId: string; code: string }) =>
      authApi.confirmSignup(challengeId, code),
    gcTime: 0,
    onSuccess: finishSignup,
  })
  const resend = useMutation({ mutationFn: authApi.resendSignup })
  return { register, confirm, resend }
}

export function useRequestPasswordReset() {
  return useMutation({ mutationFn: authApi.requestPasswordReset, gcTime: 0 })
}

export function useConfirmPasswordReset() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ token, password }: { token: string; password: string }) =>
      authApi.confirmPasswordReset(token, password),
    gcTime: 0,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: SESSION_QUERY_KEY })
    },
  })
}

export function useAccountEmailVerification() {
  const queryClient = useQueryClient()
  const request = useMutation({ mutationFn: authApi.requestEmailVerification, gcTime: 0 })
  const confirm = useMutation({
    mutationFn: authApi.confirmEmailVerification,
    gcTime: 0,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: SESSION_QUERY_KEY })
    },
  })
  return { request, confirm }
}

export function useLogout() {
  const t = useTranslations('auth.errors')
  const router = useRouter()
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: () => authApi.logout(queryClient.getQueryData<User>(SESSION_QUERY_KEY)?.id),
    retry: false,
    onError: (error) => {
      if (error instanceof ApiError && error.code === 'logout_context_mismatch') {
        forgetLogin()
        clearOrgScopedStorage()
        queryClient.clear()
        csrfStore.clear()
        window.location.reload()
        return
      }
      if (error instanceof ApiError && error.code === 'session_expired') return
      toast.error(
        t(
          error instanceof ApiError && error.code === 'confirm_logout'
            ? 'confirmLogout'
            : 'logoutFailed',
        ),
      )
    },
    onMutate: async () => {
      await queryClient.cancelQueries()
    },
    onSuccess: (result) => {
      forgetLogin()
      notifyAccessChange()
      rememberOfficeReturn(null)
      clearOrgScopedStorage()
      csrfStore.clear()
      resetRefreshBackoff()
      resetSessionExpiredFlag()
      queryClient.clear()
      if (typeof window !== 'undefined') {
        window.location.href = logoutDestination(result.idp_logout_url)
      } else {
        router.push('/login')
      }
    },
  })
}
