'use client'

import type { AttachmentAdapter, PendingAttachment, CompleteAttachment } from '@assistant-ui/react'
import { uploadFile, type UploadScope } from '@/lib/api/uploads'

export class MoldyAttachmentAdapter implements AttachmentAdapter {
  constructor(private readonly scope?: UploadScope) {}

  accept = 'image/*,text/*,application/pdf,application/json'

  async add(state: { file: File }): Promise<PendingAttachment> {
    const id = `local-${crypto.randomUUID()}`
    const isImage = state.file.type.startsWith('image/')
    return {
      id,
      type: isImage ? 'image' : 'file',
      name: state.file.name,
      contentType: state.file.type,
      file: state.file,
      status: { type: 'requires-action', reason: 'composer-send' },
    }
  }

  async send(attachment: PendingAttachment): Promise<CompleteAttachment> {
    const uploaded = this.scope
      ? await uploadFile(attachment.file, undefined, this.scope)
      : await uploadFile(attachment.file)
    const isImage = uploaded.mime_type.startsWith('image/')
    return {
      id: uploaded.id,
      type: isImage ? 'image' : 'file',
      name: uploaded.filename,
      contentType: uploaded.mime_type,
      file: attachment.file,
      status: { type: 'complete' },
      content: [],
    }
  }

  async remove(): Promise<void> {}
}

export const moldyAttachmentAdapter = new MoldyAttachmentAdapter()
