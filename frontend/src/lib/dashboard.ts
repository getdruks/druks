import type { QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import type { InboxDone, InboxDonePage } from '../api/types'

export const dashboardPoll = { refetchInterval: 30_000, refetchOnWindowFocus: true, retry: false } as const

export const dashboardWaitingQuery = {
  queryKey: ['dashboard', 'waiting'],
  queryFn: () => api.dashboardWaiting(),
}

export const inboxQuery = {
  queryKey: ['dashboard', 'inbox'],
  queryFn: () => api.inboxItems(),
}

export const updatesQuery = {
  queryKey: ['dashboard', 'updates'],
  queryFn: () => api.inboxUpdates(),
}

export const doneQuery = {
  queryKey: ['dashboard', 'done'],
  queryFn: ({ pageParam }: { pageParam: Pick<InboxDone, 'doneAt' | 'id'> | undefined }) => api.inboxDone(pageParam),
  initialPageParam: undefined as Pick<InboxDone, 'doneAt' | 'id'> | undefined,
  getNextPageParam: (page: InboxDonePage) => {
    if (!page.hasMore) return undefined
    const { id, doneAt } = page.items.at(-1)!
    return { id, doneAt }
  },
}

export function refreshDashboard(client: QueryClient) {
  void client.invalidateQueries({ queryKey: dashboardWaitingQuery.queryKey })
  void client.invalidateQueries({ queryKey: inboxQuery.queryKey })
  void client.invalidateQueries({ queryKey: doneQuery.queryKey })
}
