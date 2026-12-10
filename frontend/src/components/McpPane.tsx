import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import type { AppSettings } from '../api/types'
import { Switch } from './SettingsPanes'

export function McpPane({ app }: { app: AppSettings }) {
  const queryClient = useQueryClient()
  const connections = useQuery({
    queryKey: ['mcpConnections', app.name],
    queryFn: () => api.mcpConnections(app.name),
  })
  const connection = connections.data?.[0]
  const [isBusy, setIsBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function changeConnection() {
    setIsBusy(true)
    setError(null)
    try {
      if (connection) await api.removeMcpConnection(connection.id)
      else await api.connectMcp(app.name)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      await queryClient.invalidateQueries({ queryKey: ['mcpConnections', app.name] })
      setIsBusy(false)
    }
  }

  return (
    <div className="set-pane mcp-pane svc-pane">
      <header className="mcp-pane-head">
        <h2 className="mcp-pane-title">MCP</h2>
        <p className="mcp-pane-sub">People add this Druks’s /mcp address to their own assistant and call the Bot’s tools there.</p>
      </header>
      {connections.isPending && <p role="status">Loading MCP…</p>}
      {connections.isError && (
        <p className="mcp-error" role="alert">
          Cannot load MCP.{' '}
          <button type="button" className="druks-button" onClick={() => void connections.refetch()}>Try again</button>
        </p>
      )}
      {error && <p className="mcp-error" role="alert">{error}</p>}
      <Switch
        label="Open to people"
        on={Boolean(connection)}
        disabled={isBusy || connections.isPending || connections.isError}
        onClick={() => void changeConnection()}
      />
    </div>
  )
}
