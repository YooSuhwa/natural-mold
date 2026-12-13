'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { sharesApi } from '@/lib/api/shares'

export const shareKeys = {
  active: (conversationId: string) => ['conversations', conversationId, 'share'] as const,
  public: (shareToken: string) => ['shares', shareToken] as const,
}

export function useActiveShare(conversationId: string, enabled = true) {
  return useQuery({
    queryKey: shareKeys.active(conversationId),
    queryFn: () => sharesApi.getActive(conversationId),
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    retry: false,
    enabled: !!conversationId && enabled,
  })
}

export function useCreateShare(conversationId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => sharesApi.create(conversationId),
    onSuccess: (link) => qc.setQueryData(shareKeys.active(conversationId), link),
  })
}

export function useRevokeShare(conversationId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => sharesApi.revoke(conversationId),
    onSuccess: () => qc.setQueryData(shareKeys.active(conversationId), null),
  })
}

export function usePublicShare(shareToken: string) {
  return useQuery({
    queryKey: shareKeys.public(shareToken),
    queryFn: ({ signal }) => sharesApi.getPublic(shareToken, signal),
    enabled: !!shareToken,
    refetchOnWindowFocus: false,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnMount: 'always',
  })
}
