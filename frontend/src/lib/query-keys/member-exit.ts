import { organizationQueryKeys } from './organizations'

export const memberExitQueryKeys = {
  preview: (orgId: string, userId: string) =>
    [...organizationQueryKeys.orgAll(orgId), 'exit-preview', userId] as const,
}
