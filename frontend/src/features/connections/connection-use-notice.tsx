import { useTranslations } from 'next-intl'
import { ApiError } from '@/lib/api/client'
import type { ConnectionUse } from '@/lib/types/connections'

type ReportedUse = Omit<ConnectionUse, 'resource_type'> & {
  resource_type: ConnectionUse['resource_type'] | 'skill'
}

function isUse(value: unknown): value is ReportedUse {
  if (!value || typeof value !== 'object') return false
  return (
    'resource_type' in value &&
    (value.resource_type === 'tool' ||
      value.resource_type === 'mcp_server' ||
      value.resource_type === 'skill') &&
    'resource_id' in value &&
    typeof value.resource_id === 'string' &&
    'is_default' in value &&
    typeof value.is_default === 'boolean' &&
    (!('resource_name' in value) ||
      value.resource_name == null ||
      typeof value.resource_name === 'string')
  )
}

interface Conflict {
  resources: ReportedUse[]
  otherMembers: number
}

export function connectionConflict(error: unknown): Conflict | null {
  const details = error instanceof ApiError && error.status === 409 ? error.details : null
  const uses = new Map<string, ReportedUse>()
  for (const item of Array.isArray(details?.resources) ? details.resources : []) {
    if (!isUse(item)) continue
    const key = item.resource_type + ':' + item.resource_id
    if (!uses.get(key)?.resource_name) uses.set(key, item)
  }
  const members = details?.other_member_count
  const otherMembers = typeof members === 'number' ? members : 0
  return uses.size || otherMembers ? { resources: [...uses.values()], otherMembers } : null
}

export function ConnectionUseNotice({ resources, otherMembers }: Conflict) {
  const t = useTranslations('connections.profiles')
  return (
    <div role="alert" className="space-y-1 text-sm text-destructive">
      {resources.length > 0 && (
        <>
          <p>{t('inUse')}</p>
          <ul className="list-inside list-disc">
            {resources.map((item) => (
              <li key={item.resource_type + item.resource_id} className="break-all">
                {t(item.resource_type)} · {item.resource_name || item.resource_id}
              </li>
            ))}
          </ul>
        </>
      )}
      {otherMembers > 0 && <p>{t('otherMembers', { count: otherMembers })}</p>}
    </div>
  )
}
