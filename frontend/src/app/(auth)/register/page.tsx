'use client'

import { Suspense } from 'react'
import { useSearchParams } from 'next/navigation'

import { RegisterForm } from '@/components/auth/RegisterForm'
import { useRegister } from '@/lib/hooks/useAuth'

function RegisterPageInner() {
  const register = useRegister()
  const invitation = useSearchParams().get('invitation')
  return (
    <RegisterForm
      onSubmit={async (data) => {
        await register.mutateAsync(invitation ? { ...data, invitation_token: invitation } : data)
      }}
      isLoading={register.isPending}
      error={register.error}
    />
  )
}

export default function RegisterPage() {
  return (
    <Suspense fallback={null}>
      <RegisterPageInner />
    </Suspense>
  )
}
