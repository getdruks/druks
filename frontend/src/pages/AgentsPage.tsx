import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowDown, Bot, ChevronRight, Ellipsis, Lock, Plus } from 'lucide-react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { Account, Agent, AgentListEntry } from '../api/types'
import { AgentDeleteDialog } from '../components/AgentDeleteDialog'
import { Button } from '../components/Control'
import { FilterChip } from '../components/FilterChip'
import { Menu } from '../components/Menu'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { RelTime } from '../components/RelTime'
import { SearchField } from '../components/SearchField'
import { agentExamples, canEditAgent } from '../lib/agents'
import { initials, money } from '../lib/format'
import { harnessLabel, payerLabel } from '../lib/harnessDisplay'
import '../agents.css'
import '../workflows.css'

function markMatches(text: string, query: string) {
  if (!query) return text
  const lower = text.toLocaleLowerCase()
  const parts = []
  let start = 0
  let index = lower.indexOf(query)
  while (index >= 0) {
    parts.push(text.slice(start, index))
    start = index + query.length
    parts.push(<mark key={index}>{text.slice(index, start)}</mark>)
    index = lower.indexOf(query, start)
  }
  return [...parts, text.slice(start)]
}

export function AgentsPage({ account }: { account: Account }) {
  const agentsQuery = useQuery({ queryKey: ['agents'], queryFn: api.agents })
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('All')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [menu, setMenu] = useState<{ agent: Agent; anchor: HTMLButtonElement } | null>(null)
  const [deleting, setDeleting] = useState<Agent | null>(null)
  // Druks reads the agents and their parents one after the other. An agent whose parent is not in the list has a row of its own.
  const agents = (agentsQuery.data ?? []).map((agent, _, listed) => (
    agent.parentId && !listed.some((other) => other.id === agent.parentId) ? { ...agent, parentId: null } : agent
  ))
  const query = search.trim().toLocaleLowerCase()
  const matches = agents.filter((agent) => `${agent.name}\n${agent.description}`.toLocaleLowerCase().includes(query))
  const filters = [
    { name: 'All', results: matches },
    {
      name: 'Yours',
      results: matches.filter((agent) => agent.ownerId === account.id),
      emptyText: 'You have no agents yet.',
    },
    {
      name: 'From coworkers',
      results: matches.filter((agent) => agent.ownerId && agent.ownerId !== account.id),
      emptyText: 'No coworker has an agent for Everyone yet.',
    },
  ]
  const { results, emptyText } = filters.find(({ name }) => name === filter)!
  const isFiltered = Boolean(query) || filter !== 'All'
  const agentsWithOwnRow = agents.filter((agent) => !agent.parentId).sort((left, right) => {
    const byLastUse = new Date(right.activity.lastAskAt ?? 0).getTime() - new Date(left.activity.lastAskAt ?? 0).getTime()
    return byLastUse || left.name.localeCompare(right.name)
  })
  const resultsWithParent = results.filter((agent) => agent.parentId)
  const parentOfFirstResult = agents.find((agent) => agent.id === resultsWithParent[0]?.parentId)
  const rows: { agent: AgentListEntry; countLabel?: string; showLabel?: string; isOpen?: boolean }[] = []
  for (const agent of agentsWithOwnRow) {
    const children = agents.filter((other) => other.parentId === agent.id).sort((left, right) => left.name.localeCompare(right.name))
    const matchingChildren = isFiltered ? children.filter((child) => results.includes(child)) : []
    if (results.includes(agent) || matchingChildren.length) {
      const isOpen = expanded[agent.id] ?? matchingChildren.length > 0
      const total = `${children.length} ${children.length === 1 ? 'agent' : 'agents'}`
      const isPartial = matchingChildren.length > 0 && matchingChildren.length < children.length
      const countLabel = isPartial ? `${matchingChildren.length} of ${total}` : total
      rows.push({
        agent, isOpen,
        countLabel: children.length ? countLabel : undefined,
        showLabel: isPartial ? `Show ${matchingChildren.length} of the ${total}` : `Show the ${total}`,
      })
      if (isOpen) rows.push(...(matchingChildren.length ? matchingChildren : children).map((child) => ({ agent: child })))
    }
  }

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
            <SearchField label="Search agents" value={search} onChange={(value) => { setSearch(value); setExpanded({}) }} />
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
      {agents.length > 0 && (
        <div className="agents-chips agents-filters">
          {filters.map((option) => (
            <FilterChip
              key={option.name} value={option.name} current={filter}
              label={<>{option.name} <span className="agents-count">{option.results.length}</span></>}
              onSelect={(value) => { setFilter(value); setExpanded({}) }}
            />
          ))}
        </div>
      )}
      {agents.length > 0 && !rows.length && <p role="status">{query ? 'No agents match your search.' : emptyText}</p>}
      {rows.length > 0 && (
        <div className="wf-table-box">
          <table className="wf-table agents-table" aria-label="Agents">
            <thead>
              <tr>
                <th scope="col" style={{ width: '47%' }}>Agent</th>
                <th scope="col" style={{ width: '15%' }}>Runs on</th>
                <th scope="col" style={{ width: '19%' }}>Owner</th>
                <th scope="col" style={{ width: '15%' }} aria-sort="descending">
                  Last 7 days<span className="agents-sort" title="Newest use first"><ArrowDown size={12} aria-hidden="true" /></span>
                </th>
                <th scope="col" style={{ width: '4%' }}><span className="wf-hidden">More</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ agent, countLabel, showLabel, isOpen }) => {
                const { runs, costUsd, lastAskAt } = agent.activity
                const isMenuOpen = menu?.agent.id === agent.id
                return (
                  <tr key={agent.id} className={agent.parentId ? 'agents-child' : undefined}>
                    <th scope="row">
                      <div className="agents-ident">
                        {countLabel && (
                          <Button
                            variant="quiet" size="compact" iconOnly aria-expanded={isOpen}
                            aria-label={isOpen ? `Hide the agents under ${agent.name}` : `${showLabel} under ${agent.name}`}
                            onClick={() => setExpanded({ ...expanded, [agent.id]: !isOpen })}
                          >
                            <ChevronRight size={16} aria-hidden="true" />
                          </Button>
                        )}
                        <span className={agent.parentId ? 'druks-avatar druks-avatar--small' : 'druks-avatar'} aria-hidden="true">
                          {agent.picture ? <img src={agent.picture.url} alt="" /> : initials(agent.name)}
                        </span>
                        <div>
                          <Link className="wf-name" href={`/agents/${agent.id}`} aria-label={agent.name}>{markMatches(agent.name, query)}</Link>
                          {countLabel && <span className="agents-count">{countLabel}</span>}
                          <span className="wf-does">{markMatches(agent.description, query)}</span>
                        </div>
                      </div>
                    </th>
                    <td>
                      <span className="wf-line">{agent.modelLabel}</span>
                      {!agent.parentId && <span className="wf-sub">{harnessLabel(agent.harness)}</span>}
                    </td>
                    <td>
                      {agent.owner ? <div className="wf-person">
                        <span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.owner.username)}</span>
                        <span>{agent.ownerId === account.id ? 'You' : agent.owner.username}</span>
                      </div> : 'No owner'}
                      {agent.isPrivate && (
                        <span className="wf-sub">
                          <Lock size={13} aria-hidden="true" />Only you{agent.billing && ` · ${payerLabel(agent.billing, account.id)}`}
                        </span>
                      )}
                      {agent.channelName && <span className="wf-sub">Answers in #{agent.channelName}</span>}
                    </td>
                    <td>
                      {runs === 0 && costUsd === 0 ? (
                        <span className="wf-sub">No runs</span>
                      ) : (
                        <span className="wf-line">{runs} {runs === 1 ? 'run' : 'runs'} · {money(costUsd)}</span>
                      )}
                      {!agent.parentId && lastAskAt && <span className="wf-sub">Used <RelTime iso={lastAskAt} calendarDays /></span>}
                    </td>
                    <td>
                      <Button
                        variant="quiet" size="compact" iconOnly title="More"
                        aria-label={`More for ${agent.name}`} aria-expanded={isMenuOpen}
                        onClick={(event) => setMenu(isMenuOpen ? null : { agent, anchor: event.currentTarget })}
                      >
                        <Ellipsis size={16} aria-hidden="true" />
                      </Button>
                      {isMenuOpen && (
                        <Menu anchor={menu.anchor} onClose={closeMenu} className="agents-menu">
                          <Link className="druks-button druks-button--quiet" href={`/agents/new?duplicate=${encodeURIComponent(agent.id)}`} onClick={closeMenu}>Duplicate</Link>
                          {canEditAgent(account, agent) && <>
                            <Link className="druks-button druks-button--quiet" href={`/agents/${agent.id}/edit`} onClick={closeMenu}>Edit</Link>
                            <Button variant="danger" onClick={() => { closeMenu(); setDeleting(agent) }}>Delete</Button>
                          </>}
                        </Menu>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {query && results.length > 0 && (
        <p className="agents-matches" role="status">
          {results.length} {results.length === 1 ? 'agent matches' : 'agents match'} “{search.trim()}”.
          {resultsWithParent.length === 1 && ` ${results.length === 1 ? 'It' : 'One of them'} is shown under ${parentOfFirstResult?.name}.`}
          {resultsWithParent.length > 1 && ` ${resultsWithParent.length} of them are shown under other agents.`}
        </p>
      )}
      {deleting && <AgentDeleteDialog agent={deleting} account={account} onClose={() => setDeleting(null)} onDeleted={() => setDeleting(null)} />}
    </Page>
  )
}
