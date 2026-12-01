import { useState } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { App } from '../App'
import type { Identity } from '../api/types'
import { UserPreferencesProvider } from '../lib/preferences'

// The query cache is keyed to the account: an identity change remounts it, so
// nothing cached for one account can render for the next.
export function AuthedApp({ identity }: { identity: Identity }) {
  return <QueryCacheMount key={identity.account.id} identity={identity} />
}

function QueryCacheMount({ identity }: { identity: Identity }) {
  const [queryClient] = useState(() => {
    const client = new QueryClient({
      defaultOptions: {
        queries: {
          // SSE delivers freshness; snapshots are explicit refetches.
          refetchOnWindowFocus: false,
          retry: 1,
          staleTime: 30_000,
        },
      },
    })
    // The app opens on the identity that the bootstrap read.
    client.setQueryData(['identity'], identity)
    return client
  })
  return (
    <QueryClientProvider client={queryClient}>
      <UserPreferencesProvider accountId={identity.account.id}>
        <App account={identity.account} />
      </UserPreferencesProvider>
    </QueryClientProvider>
  )
}
