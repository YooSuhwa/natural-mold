'use client'

import { useEffect } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { claimSuperUserWelcomeToast } from '@/lib/auth/session-flags'
import type { User } from '@/lib/types/user'

export function useSuperUserWelcomeToast(user: User) {
  const t = useTranslations('auth.onboarding')

  useEffect(() => {
    if (!user.is_super_user) return
    if (typeof window === 'undefined') return

    const createdAt = user.created_at ? new Date(user.created_at).getTime() : 0
    const fresh = Date.now() - createdAt < 5 * 60 * 1000
    if (!fresh) return
    if (!claimSuperUserWelcomeToast()) return

    toast.success(t('superUserToast'), {
      description: t('superUserToastDesc'),
      duration: 6000,
    })
  }, [user.is_super_user, user.created_at, t])
}
