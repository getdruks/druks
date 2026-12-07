import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot, Ellipsis, Lock, Plus, Search, Users } from 'lucide-react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { Account, Agent } from '../api/types'
import { AgentDeleteDialog } from '../components/AgentDeleteDialog'
import { Button } from '../components/Control'
import { Menu } from '../components/Menu'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { RelTime } from '../components/RelTime'
import { agentExamples, canEditAgent } from '../lib/agents'
import { initials, money } from '../lib/format'
import { harnessLabel, payerLabel } from '../lib/harnessDisplay'
import '../agents.css'

export function AgentsPage({ account }: { account: Account }) {
  const agentsQuery = useQuery({ queryKey: ['agents'], queryFn: api.agents })
  const [search, setSearch] = useState('')
  const [menu, setMenu] = useState<{ agent: Agent; anchor: HTMLButtonElement } | null>(null)
  const [deleting, setDeleting] = useState<Agent | null>(null)
  const agents = agentsQuery.data ?? []
  const query = search.trim().toLocaleLowerCase()
  const matches = agents.filter((agent) => `${agent.name}\n${agent.description}`.toLocaleLowerCase().includes(query))
  const groups = [
    { id: 'yours', name: 'Yours', agents: matches.filter((agent) => agent.ownerId === account.id) },
    { id: 'coworkers', name: 'From coworkers', agents: matches.filter((agent) => agent.ownerId !== account.id) },
  ]

  function closeMenu() {
    menu?.anchor.focus()
    setMenu(null)
  }
  return (
    <Page inset>
      <PageHeading
        className="agents-heading"
        title="Agents"
        description="Talk to an agent in Chat or Slack. Each one has its own instructions, skills and model."
        icon={<Bot size={20} />}
        actions={agents.length > 0 && (
          <>
            <label className="druks-field druks-field--compact agents-search">
              <Search size={16} aria-hidden="true" />
              <input type="search" aria-label="Search agents" placeholder="Search agents" value={search} onChange={(event) => setSearch(event.target.value)} />
            </label>
            <Link className="druks-button druks-button--primary druks-button--compact" href="/agents/new"><Plus size={16} aria-hidden="true" />New agent</Link>
          </>
        )}
      />
      {agentsQuery.isPending && <p role="status">Loading agents…</p>}
      {agentsQuery.isError && <p role="alert">Could not load agents. <Button onClick={() => void agentsQuery.refetch()}>Try again</Button></p>}
      {agentsQuery.isSuccess && agents.length === 0 && (
        <div className="druks-empty-state agents-empty">
          <span className="druks-avatar druks-avatar--large" aria-hidden="true"><Bot size={26} /></span>
          <h2>No agents yet</h2>
          <p>An agent is a teammate with its own instructions, skills and model. Make one, then talk to it in Chat or in Slack.</p>
          <Link className="druks-button druks-button--primary" href="/agents/new"><Plus size={16} aria-hidden="true" />New agent</Link>
          <div className="agents-examples">Or start from an example: {agentExamples.map((example) => <Link key={example.label} className="druks-button druks-button--compact" href={`/agents/new?description=${encodeURIComponent(example.description)}`}>{example.label}</Link>)}</div>
        </div>
      )}
      {agents.length > 0 && matches.length === 0 && <p role="status">No agents match your search.</p>}
      {groups.filter((group) => group.agents.length > 0).map((group) => (
        <section className="agents-group" key={group.id} aria-labelledby={`group-${group.id}`}>
          <header className="agents-group-head">
            <h2 id={`group-${group.id}`}>{group.name} <span>{group.agents.length}</span></h2>
            <span className="agents-col-label">Runs on</span>
            <span className="agents-col-label">{group.id === 'yours' ? 'Access' : 'Owner'}</span>
            <span className="agents-col-label">Last 7 days</span>
          </header>
          <ul className="agents-rows">
            {group.agents.map((agent) => (
              <li className="agents-row" key={agent.id}>
                <Link className="agents-ident" href={`/agents/${agent.id}`}>
                  <span className="druks-avatar" aria-hidden="true">
                    {agent.picture ? <img src={agent.picture.url} alt="" /> : initials(agent.name)}
                  </span>
                  <span className="agents-ident-text"><strong>{agent.name}</strong><span>{agent.description}</span></span>
                </Link>
                <div className="agents-row-meta">
                  <div className="agents-cell"><span>{agent.modelLabel}</span><small>{harnessLabel(agent.harness)}</small></div>
                  <div className="agents-cell">
                    {group.id === 'yours' ? (
                      <span className="druks-badge druks-badge--tinted">
                        {agent.isPrivate ? <Lock size={16} aria-hidden="true" /> : <Users size={16} aria-hidden="true" />}
                        {agent.isPrivate ? 'Only you' : 'Everyone'}
                      </span>
                    ) : (
                      <span className="agents-person"><span className="agents-narrow-only">Owner</span><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.owner.username)}</span><span>{agent.owner.username}</span></span>
                    )}
                    {agent.channelName && <small>Answers in #{agent.channelName}</small>}
                    {agent.isPrivate && agent.billing && (
                      <small>Runs on {payerLabel(agent.billing, account.id)}</small>
                    )}
                  </div>
                  <div className="agents-cell">
                    <span>{agent.activity.runs} {agent.activity.runs === 1 ? 'run' : 'runs'} · {money(agent.activity.costUsd)}</span>
                    {agent.activity.lastAskAt && <small>Used <RelTime iso={agent.activity.lastAskAt} calendarDays /></small>}
                  </div>
                </div>
                <div className="agents-actions">
                  <Button variant="quiet" size="compact" iconOnly aria-label={`More for ${agent.name}`} title="More" aria-expanded={menu?.agent.id === agent.id} onClick={(event) => setMenu(menu?.agent.id === agent.id ? null : { agent, anchor: event.currentTarget })}>
                    <Ellipsis size={16} aria-hidden="true" />
                  </Button>
                  {menu?.agent.id === agent.id && (
                    <Menu anchor={menu.anchor} onClose={closeMenu} className="agents-menu">
                      <Link className="druks-button druks-button--quiet" href={`/agents/new?duplicate=${encodeURIComponent(agent.id)}`} onClick={closeMenu}>Duplicate</Link>
                      {canEditAgent(account, agent) && <>
                        <Link className="druks-button druks-button--quiet" href={`/agents/${agent.id}/edit`} onClick={closeMenu}>Edit</Link>
                        <Button variant="danger" onClick={() => { closeMenu(); setDeleting(agent) }}>Delete</Button>
                      </>}
                    </Menu>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {deleting && <AgentDeleteDialog agent={deleting} account={account} onClose={() => setDeleting(null)} onDeleted={() => setDeleting(null)} />}
    </Page>
  )
}
