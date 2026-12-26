import type { QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import type { InboxDone, InboxDonePage } from '../api/types'

export const inboxWaitingQuery = {
  queryKey: ['inbox', 'waiting'],
  queryFn: () => api.inboxWaiting(),
}

export const needsYouQuery = {
  queryKey: ['inbox', 'needs-you'],
  queryFn: () => api.needsYouItems(),
}

export const updatesQuery = {
  queryKey: ['inbox', 'updates'],
  queryFn: () => api.inboxUpdates(),
}

export const doneQuery = {
  queryKey: ['inbox', 'done'],
  queryFn: ({ pageParam }: { pageParam: Pick<InboxDone, 'doneAt' | 'id'> | undefined }) => api.inboxDone(pageParam),
  initialPageParam: undefined as Pick<InboxDone, 'doneAt' | 'id'> | undefined,
  getNextPageParam: (page: InboxDonePage) => {
    if (!page.hasMore) return undefined
    const { id, doneAt } = page.items.at(-1)!
    return { id, doneAt }
  },
}

export function refreshInbox(client: QueryClient) {
  void client.invalidateQueries({ queryKey: inboxWaitingQuery.queryKey })
  void client.invalidateQueries({ queryKey: needsYouQuery.queryKey })
  void client.invalidateQueries({ queryKey: doneQuery.queryKey })
}
