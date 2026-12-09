import { apiFetch } from './client'

export type PermissionResourceType =
  | 'tool'
  | 'mcp_server'
  | 'credential'
  | 'skill'
  | 'marketplace_item'

export interface ResourcePermissionList {
  items: { id: string; my_permissions: string[] }[]
}

export const RESOURCE_PERMISSION_BATCH = 100

export const resourcePermissionsApi = {
  list: (type: PermissionResourceType, ids: readonly string[]) => {
    const query = ids.map((id) => `ids=${encodeURIComponent(id)}`).join('&')
    return apiFetch<ResourcePermissionList>(`/api/resources/${type}/permissions?${query}`)
  },
}
