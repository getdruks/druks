import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { Account, Agent } from '../api/types'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import '../agents.css'

export function AgentsPage({ account }: { account: Account }) {
  const queryClient = useQueryClient()
  const agentsQuery = useQuery({ queryKey: ['agents'], queryFn: api.agents })
  const accountsQuery = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const agents = agentsQuery.data ?? []
  const usernames = new Map((accountsQuery.data ?? []).map((entry) => [entry.id, entry.username]))
  const isAdmin = account.role === 'admin'

  async function deleteAgent(agent: Agent) {
    if (window.confirm(`Delete agent ${agent.name}? This also deletes every conversation with it and stops their schedules.`)) {
      setBusy(true)
      setError(null)
      try {
        await api.deleteAgent(agent.id)
        await queryClient.invalidateQueries({ queryKey: ['agents'] })
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : String(caught))
      } finally {
        setBusy(false)
      }
    }
  }

  return (
    <Page inset className="agents-page">
      <header className="agents-head">
        <div>
          <h1>Agents</h1>
          <p>An agent has its own instructions, skills and model. A private agent shows only to its owner and the admins.</p>
        </div>
        <Link className="druks-button druks-button--primary" href="/agents/new">Add agent</Link>
      </header>
      {agentsQuery.isPending && <p role="status">Loading agents…</p>}
      {agentsQuery.isError && <p role="alert">Could not load agents. <Button onClick={() => void agentsQuery.refetch()}>Try again</Button></p>}
      {error && <p className="mcp-error" role="alert">{error}</p>}
      {agentsQuery.isSuccess && agents.length === 0 && <p>There are no agents yet.</p>}
      {agents.length > 0 && (
        <table className="connections-table agents-table" aria-label="Agents">
          <thead><tr><th scope="col">Agent</th><th scope="col">Description</th><th scope="col">Owner</th><th scope="col">Visibility</th><th scope="col">Actions</th></tr></thead>
          <tbody>
            {agents.map((agent) => (
              <tr key={agent.id}>
                <th scope="row"><Link className="connection-name" href={`/agents/${agent.id}`}>{agent.name}</Link></th>
                <td data-label="Description">{agent.description}</td>
                <td data-label="Owner">{usernames.get(agent.ownerId)}</td>
                <td data-label="Visibility">{agent.isPrivate ? 'Private' : 'Public'}</td>
                <td className="connection-actions">
                  {(isAdmin || agent.ownerId === account.id) && (
                    <div className="mcp-actions">
                      <Link className="druks-button" href={`/agents/${agent.id}/edit`}>Edit</Link>
                      <Button variant="danger" onClick={() => void deleteAgent(agent)} disabled={busy}>Delete</Button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Page>
  )
}
