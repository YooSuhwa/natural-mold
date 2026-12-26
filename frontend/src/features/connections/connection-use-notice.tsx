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

export function resourceUses(error: unknown) {
  const resources =
    error instanceof ApiError && error.status === 409 ? error.details?.resources : null
  if (!Array.isArray(resources)) return []
  const uses = new Map<string, ReportedUse>()
  for (const item of resources) {
    if (!isUse(item)) continue
    const key = item.resource_type + ':' + item.resource_id
    if (!uses.get(key)?.resource_name) uses.set(key, item)
  }
  return [...uses.values()]
}

export function ConnectionUseNotice({ resources }: { resources: ReportedUse[] }) {
  const t = useTranslations('connections.profiles')
  return (
    <div role="alert" className="space-y-1 text-sm text-destructive">
      <p>{t('inUse')}</p>
      <ul className="list-inside list-disc">
        {resources.map((item) => (
          <li key={item.resource_type + item.resource_id} className="break-all">
            {t(item.resource_type)} · {item.resource_name || item.resource_id}
          </li>
        ))}
      </ul>
    </div>
  )
}
