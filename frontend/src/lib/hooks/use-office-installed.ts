'use client'

import { useQuery } from '@tanstack/react-query'

export function useOfficeInstalled(enabled: boolean) {
  return useQuery({
    queryKey: ['office', 'installation'],
    enabled,
    queryFn: async ({ signal }) => {
      const response = await fetch('/office/availability.txt', {
        signal,
        cache: 'no-store',
        credentials: 'same-origin',
        redirect: 'error',
      })
      return response.ok && (await response.text()).trim() === 'moldy-office-v1'
    },
    staleTime: 60_000,
    retry: false,
  })
}
