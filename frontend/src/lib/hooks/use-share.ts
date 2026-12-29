'use client'

import { useEffect } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '@/lib/api/errors'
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

export function useUpdateShare(conversationId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => sharesApi.update(conversationId),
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

export function isPublicShareUnavailable(error: unknown) {
  return error instanceof ApiError && error.status === 404
}

export function usePublicShare(shareToken: string) {
  const query = useQuery({
    queryKey: shareKeys.public(shareToken),
    queryFn: ({ signal }) => sharesApi.getPublic(shareToken, signal),
    enabled: !!shareToken,
    refetchOnWindowFocus: 'always',
    networkMode: 'always',
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnMount: 'always',
  })
  const { refetch } = query
  useEffect(() => {
    if (!shareToken) return
    const check = () => {
      if (!document.hidden) void refetch({ cancelRefetch: false })
    }
    window.addEventListener('focus', check)
    return () => window.removeEventListener('focus', check)
  }, [refetch, shareToken])
  return query
}
