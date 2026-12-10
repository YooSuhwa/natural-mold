'use client'

import { useCapability } from '@/lib/hooks/use-resource-permissions'

export function useCanPublishMarketplace(): boolean {
  return useCapability('cap_publish_marketplace')
}
