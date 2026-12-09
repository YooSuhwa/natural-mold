import { API_BASE } from '@/lib/api/client'
import type { User } from '@/lib/types/user'

export async function getAuthPageSession(): Promise<User | null> {
  const res = await fetch(`${API_BASE}/api/auth/me`, { credentials: 'include' })
  if (!res.ok) return null
  return (await res.json()) as User
}
