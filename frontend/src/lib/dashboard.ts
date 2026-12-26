import type { QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'

export const dashboardPoll = { refetchInterval: 30_000, refetchOnWindowFocus: true, retry: false } as const

export const dashboardWaitingQuery = {
  queryKey: ['dashboard', 'waiting'],
  queryFn: () => api.dashboardWaiting(),
}

export const inboxQuery = {
  queryKey: ['dashboard', 'inbox'],
  queryFn: () => api.inboxQuestions(),
}

export function refreshDashboard(client: QueryClient) {
  void client.invalidateQueries({ queryKey: dashboardWaitingQuery.queryKey })
  void client.invalidateQueries({ queryKey: inboxQuery.queryKey })
}
