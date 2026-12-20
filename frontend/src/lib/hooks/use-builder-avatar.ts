import { useMutation } from '@tanstack/react-query'
import { builderApi, type BuilderAvatarUploadRequest } from '@/lib/api/builder'

export function useBuilderAvatarUpload(sessionId: string) {
  return useMutation({
    mutationFn: (upload: BuilderAvatarUploadRequest) => builderApi.uploadAvatar(sessionId, upload),
  })
}
