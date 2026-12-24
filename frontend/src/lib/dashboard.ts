import type { QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'

export const dashboardPoll = { refetchInterval: 30_000, refetchOnWindowFocus: true, retry: false } as const

export const waitingQuery = {
  queryKey: ['dashboard', 'waiting'],
  queryFn: () => api.dashboardWaiting(),
}

export function refreshWaiting(client: QueryClient) {
  void client.invalidateQueries({ queryKey: waitingQuery.queryKey })
  void client.invalidateQueries({ queryKey: ['dashboard', 'overview'] })
}
