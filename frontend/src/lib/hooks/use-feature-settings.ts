'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { featureSettingsApi } from '@/lib/api/feature-settings'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'
import type { MySetting, MySettings, SettingValue } from '@/lib/types/feature-settings'
import { useTenantMutation } from './use-tenant-admin'

export const CHAT_STEER = 'chat.steer'
export const CHAT_RUNNING_ENTER = 'chat.running_enter'
export const CHAT_WORK_NOTIFICATIONS = 'chat.work_notifications'
export const WORK_NOTICE_DELIVERY = 'chat.work_notifications.delivery'
export const CHAT_PAST_CONVERSATIONS = 'chat.past_conversations'
export const CHAT_CONVERSATION_MESSAGES = 'chat.conversation_messages'
export const CHAT_CONVERSATION_MESSAGES_RECEIVE = 'chat.conversation_messages.receive'
export const AGENTS_ASYNC_SUBAGENTS = 'agents.async_subagents'
export const CHAT_GOALS = 'chat.goals'

export const featureSettingKeys = {
  mine: ['me', 'settings'] as const,
  company: (tenantId: string) => [...tenantAdminKeys.all(tenantId), 'features'] as const,
  organization: (orgId: string) => [...organizationQueryKeys.orgAll(orgId), 'features'] as const,
}

/** What applies to the signed-in user in the active organization. */
export function useMySettings() {
  return useQuery({
    queryKey: featureSettingKeys.mine,
    queryFn: featureSettingsApi.mine,
    staleTime: 60_000,
    refetchInterval: 60_000,
    refetchOnWindowFocus: 'always',
    retry: false,
  })
}

function valueOf(settings: MySettings | undefined, key: string): SettingValue | undefined {
  return settings?.settings.find((item) => item.key === key)?.value
}

/** A feature is shown only once the server says it is on; while loading it is off. */
export function useFeatureEnabled(key: string): boolean {
  const query = useMySettings()
  return !query.isError && valueOf(query.data, key) === true
}

/** Whether agents can add inbox entries while the user has the conversation open. */
export function useAgentInboxAccepting(): boolean {
  const { data } = useMySettings()
  if (data?.inbox_agent_sources_enabled !== undefined) return data.inbox_agent_sources_enabled
  // The first inbox-capable servers exposed this stop through the conversation-messages
  // registry entry. A company may turn C3 off while still accepting child results.
  const messaging = data?.settings.find((setting) => setting.key === 'chat.conversation_messages')
  return messaging !== undefined && messaging.reason !== 'operator_stop'
}

/** Whether this installation lets "지금 반영" carry attachments and references; off while loading. */
export function useSteerAttachmentsEnabled(): boolean {
  const query = useMySettings()
  return !query.isError && query.data?.steer_attachments_enabled === true
}

/** One setting as it applies to me, with the layer that blocks it when it is off. */
export function useMySetting(key: string): MySetting | undefined {
  return useMySettings().data?.settings.find((item) => item.key === key)
}

export function useMySettingValue(key: string): SettingValue | undefined {
  return valueOf(useMySettings().data, key)
}

export function useUpdateMySettings() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: featureSettingsApi.patchMine,
    onSuccess: (settings) => queryClient.setQueryData(featureSettingKeys.mine, settings),
  })
}

export function useCompanyFeatures(tenantId: string) {
  return useQuery({
    queryKey: featureSettingKeys.company(tenantId),
    queryFn: () => featureSettingsApi.company(tenantId),
    retry: false,
  })
}

export interface FeatureWrite {
  key: string
  /** A switch's boolean or a limit's choice; `null` follows the layer above again. */
  value: SettingValue | null
  version: string
}

/** A feature the company or organization changes also changes what applies to me. */
function useRefreshMine() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: featureSettingKeys.mine }),
      queryClient.invalidateQueries({
        queryKey: organizationQueryKeys.orgAdminRoot,
        predicate: (query) => query.queryKey.at(-1) === 'features',
      }),
    ])
}

export function useSaveCompanyFeature(tenantId: string) {
  const refreshMine = useRefreshMine()
  const mutation = useTenantMutation(tenantId, ({ key, value, version }: FeatureWrite) =>
    featureSettingsApi.putCompany(tenantId, key, value, version).finally(refreshMine),
  )
  return mutation
}

export function useOrganizationFeatures(orgId: string) {
  return useQuery({
    queryKey: featureSettingKeys.organization(orgId),
    queryFn: () => featureSettingsApi.organization(orgId),
    retry: false,
  })
}

export function useSaveOrganizationFeature(orgId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ key, value, version }: FeatureWrite) =>
      featureSettingsApi.putOrganization(orgId, key, value, version),
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: organizationQueryKeys.orgAll(orgId) }),
        queryClient.invalidateQueries({ queryKey: featureSettingKeys.mine }),
      ]),
  })
}
