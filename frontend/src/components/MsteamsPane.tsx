import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'

/** The signed-in person's Microsoft account, which the Druks bot in Microsoft Teams knows
 * them by. */
export function MsteamsPane() {
  const queryClient = useQueryClient()
  const connections = useQuery({ queryKey: ['connections'], queryFn: api.listConnections })
  const [isBusy, setIsBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const account = connections.data?.find(
    (connection) => connection.provider === 'microsoft_teams' && !connection.revokedAt,
  )

  function disconnect(connectionId: string) {
    setIsBusy(true)
    setError(null)
    void api
      .disconnectConnection(connectionId)
      .then(() => queryClient.invalidateQueries({ queryKey: ['connections'] }))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setIsBusy(false))
  }

  return (
    <div className="set-pane mcp-pane svc-pane">
      <header className="mcp-pane-head">
        <h2 className="mcp-pane-title">Microsoft Teams</h2>
        <p className="mcp-pane-sub">
          Write to the bot in a personal chat. Your agent answers there, with your tools.
        </p>
      </header>
      {connections.isPending && <p role="status">Loading Microsoft Teams…</p>}
      {error && (
        <div className="mcp-error" role="alert">
          {error}
        </div>
      )}
      {connections.isSuccess && (
        <div className="druks-panel svc-facts">
          <div className="svc-fact">
            <span className="svc-fact-key">Your account</span>
            <span className="svc-fact-val">
              {account ? (account.identity.name ?? account.identity.email) : 'Not connected'}
            </span>
            <span className="svc-actions">
              {account ? (
                <button
                  className="druks-button druks-button--danger"
                  onClick={() => disconnect(account.id)}
                  disabled={isBusy}
                >
                  Disconnect
                </button>
              ) : (
                <a
                  className="druks-button druks-button--primary"
                  href={`/api/oauth/microsoft_teams/connect?next=${encodeURIComponent(window.location.pathname)}`}
                >
                  Connect Microsoft Teams
                </a>
              )}
            </span>
          </div>
        </div>
      )}
    </div>
  )
}
