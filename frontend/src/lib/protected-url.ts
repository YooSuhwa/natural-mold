import { versionProtectedUrl } from '@moldy/room-client/protected-urls'
import { API_BASE } from './api/client'

export function withProtectedFileVersion(url: string, variant?: 'preview' | 'original') {
  return versionProtectedUrl(url, API_BASE, variant)
}
