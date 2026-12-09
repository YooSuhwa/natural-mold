import { apiFetch } from './client'
import type {
  SystemLlmRole,
  SystemLlmSettingOut,
  SystemLlmSettingUpdate,
} from '@/lib/types/system-llm-setting'

export const systemLlmSettingsApi = {
  list: () => apiFetch<SystemLlmSettingOut[]>('/api/system-llm-settings'),
  update: (role: SystemLlmRole, data: SystemLlmSettingUpdate) =>
    apiFetch<SystemLlmSettingOut>(`/api/system-llm-settings/${role}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
}
