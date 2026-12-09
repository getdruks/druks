import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import type { AppSettings } from '../api/types'
import { Switch } from './SettingsPanes'

export function McpLinkPane({ app }: { app: AppSettings }) {
  const queryClient = useQueryClient()
  const links = useQuery({
    queryKey: ['mcpLinks', app.name],
    queryFn: () => api.mcpLinks(app.name),
  })
  const connection = links.data?.[0]
  const [isBusy, setIsBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function changeLink() {
    setIsBusy(true)
    setError(null)
    try {
      if (connection) await api.removeMcpLink(connection.id)
      else await api.linkMcp(app.name)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      await queryClient.invalidateQueries({ queryKey: ['mcpLinks', app.name] })
      setIsBusy(false)
    }
  }

  return (
    <div className="set-pane mcp-pane svc-pane">
      <header className="mcp-pane-head">
        <h2 className="mcp-pane-title">MCP link</h2>
        <p className="mcp-pane-sub">People use the Bot’s tools from their own assistant through this link.</p>
      </header>
      {links.isPending && <p role="status">Loading MCP link…</p>}
      {links.isError && (
        <p className="mcp-error" role="alert">
          Cannot load the MCP link.{' '}
          <button type="button" className="druks-button" onClick={() => void links.refetch()}>Try again</button>
        </p>
      )}
      {error && <p className="mcp-error" role="alert">{error}</p>}
      <Switch
        label="MCP link"
        on={Boolean(connection)}
        disabled={isBusy || links.isPending || links.isError}
        onClick={() => void changeLink()}
      />
    </div>
  )
}
