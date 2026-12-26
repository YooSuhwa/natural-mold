'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { featureSettingsApi, timezoneApi, type TimezoneView } from '@/lib/api/feature-settings'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'
import type { MySetting, MySettings, SettingValue } from '@/lib/types/feature-settings'
import { useTenantMutation } from './use-tenant-admin'

export const CHAT_STEER = 'chat.steer'
export const CHAT_GATE_REVIEW = 'chat.gate_review'
export const CHAT_RUNNING_ENTER = 'chat.running_enter'
export const CHAT_WORK_NOTIFICATIONS = 'chat.work_notifications'
export const WORK_NOTICE_DELIVERY = 'chat.work_notifications.delivery'
export const CHAT_PAST_CONVERSATIONS = 'chat.past_conversations'
export const CHAT_CONVERSATION_MESSAGES = 'chat.conversation_messages'
export const CHAT_CONVERSATION_MESSAGES_RECEIVE = 'chat.conversation_messages.receive'
export const AGENTS_ASYNC_SUBAGENTS = 'agents.async_subagents'
export const CHAT_GOALS = 'chat.goals'

export const featureSettingKeys = {
  timezone: (orgId?: string) =>
    [...(orgId ? organizationQueryKeys.orgAll(orgId) : ['me']), 'execution-timezone'] as const,
  mine: ['me', 'settings'] as const,
  company: (tenantId: string) => [...tenantAdminKeys.all(tenantId), 'features'] as const,
  organization: (orgId: string) => [...organizationQueryKeys.orgAll(orgId), 'features'] as const,
}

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

export function useFeatureEnabled(key: string): boolean {
  const query = useMySettings()
  return !query.isError && valueOf(query.data, key) === true
}

export function useAgentInboxAccepting(): boolean {
  const { data } = useMySettings()
  if (data?.inbox_agent_sources_enabled !== undefined) return data.inbox_agent_sources_enabled
  const messaging = data?.settings.find((setting) => setting.key === 'chat.conversation_messages')
  return messaging !== undefined && messaging.reason !== 'operator_stop'
}

export function useSteerAttachmentsEnabled(): boolean {
  const query = useMySettings()
  return !query.isError && query.data?.steer_attachments_enabled === true
}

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
  value: SettingValue | null
  version: string
}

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

export function useExecutionTimezone(orgId?: string) {
  const client = useQueryClient()
  const queryKey = featureSettingKeys.timezone(orgId)
  const query = useQuery({ queryKey, queryFn: () => timezoneApi.get(orgId), retry: false })
  const save = useMutation({
    mutationFn: (data: TimezoneView) => timezoneApi.save(data, orgId),
    onSuccess: (result) => client.setQueryData(queryKey, result),
    onSettled: () =>
      client.invalidateQueries({
        queryKey: orgId ? organizationQueryKeys.orgAll(orgId) : queryKey,
      }),
  })
  return { query, save }
}
