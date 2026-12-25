'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { skillsApi } from '@/lib/api/skills'
import { isNotFoundError, isSkillHeldError } from '@/lib/api/error-ui'
import { skillQueryKeys, type SkillListQueryParams } from '@/lib/query-keys/skills'
import { toolApprovalQueryKeys } from '@/lib/query-keys/tool-approval'
import type { ToolApprovalToolV1 } from '@/lib/types/runtime-policy'
import { requiredQueryValue } from './required-query-value'
import type {
  SkillRequirement,
  SkillContentUpdateRequest,
  SkillCreateRequest,
  SkillMetadataUpdateRequest,
} from '@/lib/types/skill'

export function getSkillExportUrl(skillId: string): string {
  return skillsApi.exportUrl(skillId)
}

export function isSkillNotFoundError(error: unknown): boolean {
  return isNotFoundError(error)
}

export function useSkills(params?: SkillListQueryParams) {
  return useQuery({
    queryKey: skillQueryKeys.list(params),
    queryFn: () => skillsApi.list(params),
    staleTime: 30_000,
  })
}

function whileHeld({ state }: { state: { error: unknown } }) {
  return isSkillHeldError(state.error) ? 5_000 : false
}

export function useSkill(id: string | null | undefined) {
  return useQuery({
    queryKey: skillQueryKeys.detail(id),
    queryFn: () => skillsApi.get(requiredQueryValue(id, 'skill id')),
    enabled: !!id,
    staleTime: 30_000,
    refetchInterval: whileHeld,
  })
}

export function useSkillFiles(id: string | null | undefined) {
  return useQuery({
    queryKey: skillQueryKeys.files(id),
    queryFn: () => skillsApi.listFiles(requiredQueryValue(id, 'skill id')),
    enabled: !!id,
    refetchInterval: whileHeld,
  })
}

export function useSkillContent(id: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: skillQueryKeys.content(id),
    queryFn: () => skillsApi.getContent(requiredQueryValue(id, 'skill id')),
    enabled: !!id && enabled,
    refetchInterval: whileHeld,
  })
}

export function useCreateTextSkill() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: SkillCreateRequest) => skillsApi.createText(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: skillQueryKeys.all }),
  })
}

export function useUploadPackageSkill() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (file: File) => skillsApi.uploadPackage(file),
    onSuccess: () => qc.invalidateQueries({ queryKey: skillQueryKeys.all }),
  })
}

export function useUpdateSkillMetadata() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: SkillMetadataUpdateRequest }) =>
      skillsApi.patchMetadata(id, data),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: skillQueryKeys.all })
      qc.invalidateQueries({ queryKey: skillQueryKeys.detail(id) })
    },
  })
}

export function useSetSkillApprovalDefault() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, value }: { id: string; value: ToolApprovalToolV1 | null }) =>
      skillsApi.setApprovalDefault(id, value),
    onSettled: (_data, _error, { id }) =>
      Promise.all([
        qc.invalidateQueries({ queryKey: skillQueryKeys.all }),
        qc.invalidateQueries({ queryKey: skillQueryKeys.detail(id) }),
        qc.invalidateQueries({ queryKey: toolApprovalQueryKeys.all }),
      ]),
  })
}

export function useUpdateSkillContent() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: SkillContentUpdateRequest }) =>
      skillsApi.putContent(id, data),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: skillQueryKeys.all })
      qc.invalidateQueries({ queryKey: skillQueryKeys.detail(id) })
      qc.invalidateQueries({ queryKey: skillQueryKeys.content(id) })
    },
  })
}

export function useDeleteSkill() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => skillsApi.delete(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: skillQueryKeys.all }),
  })
}

export function useSetSkillFile(skillId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ path, content }: { path: string; content: string }) =>
      skillsApi.setFile(skillId, path, content),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: skillQueryKeys.all })
      qc.invalidateQueries({ queryKey: skillQueryKeys.detail(skillId) })
      qc.invalidateQueries({ queryKey: skillQueryKeys.files(skillId) })
    },
  })
}

export function useDeleteSkillFile(skillId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (path: string) => skillsApi.deleteFile(skillId, path),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: skillQueryKeys.all })
      qc.invalidateQueries({ queryKey: skillQueryKeys.detail(skillId) })
      qc.invalidateQueries({ queryKey: skillQueryKeys.files(skillId) })
    },
  })
}

export function useSkillRequirements(id: string) {
  const qc = useQueryClient()
  const query = useQuery({
    queryKey: skillQueryKeys.requirements(id),
    queryFn: () => skillsApi.requirements(id),
    retry: false,
  })
  const save = useMutation({
    mutationFn: ({ etag, rows }: { etag: string; rows: SkillRequirement[] }) =>
      skillsApi.putRequirements(id, etag, rows),
    onSettled: () => qc.invalidateQueries({ queryKey: skillQueryKeys.detail(id) }),
  })
  return { query, save }
}
