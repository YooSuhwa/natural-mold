'use client'

import { useEffect, type ReactNode } from 'react'
import { usePathname, useRouter } from 'next/navigation'
import { Loader2Icon } from 'lucide-react'

import { useSession } from '@/lib/auth/session'

interface Props {
  children: ReactNode
  fallback?: ReactNode
}

export function AuthGuard({ children, fallback }: Props) {
  const { data, isLoading, isFetched } = useSession()
  const router = useRouter()
  const pathname = usePathname()

  useEffect(() => {
    if (!isFetched) return
    if (data === null) {
      const callback = encodeURIComponent(pathname || '/')
      router.replace(`/login?callbackUrl=${callback}`)
    }
  }, [data, isFetched, pathname, router])

  if (isLoading || !isFetched) {
    return (
      fallback ?? (
        <div className="flex h-screen items-center justify-center">
          <Loader2Icon className="size-6 animate-spin text-muted-foreground" aria-hidden />
        </div>
      )
    )
  }

  if (!data) return null
  return <>{children}</>
}
