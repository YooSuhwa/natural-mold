import { apiFetch } from './client'

export interface InvitationAccepted {
  org_id: string | null
  tenant_id: string
  user_id: string
}

export const invitationsApi = {
  accept: (token: string) =>
    apiFetch<InvitationAccepted>('/api/invitations/accept', {
      method: 'POST',
      body: JSON.stringify({ token }),
    }),
}
