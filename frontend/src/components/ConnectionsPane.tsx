import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronRight, CircleX, ExternalLink, Link as LinkIcon, TriangleAlert, User, Users } from 'lucide-react'
import { useContext, useEffect, useEffectEvent, useRef, useState, type Ref } from 'react'
import ReactMarkdown from 'react-markdown'
import { Link, useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { Connection, Service } from '../api/types'
import {
  accountName, accountUsers, connectionDate, connectionIdentity, connectionsPath, declarerLabel, servicePath,
  serviceState, serviceSteps, stops, toggleApp, type ListedService, type Problem,
} from '../lib/connections'
import { refreshInbox } from '../lib/inbox'
import { useTimezone } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import { workflowLabel } from '../lib/workflows'
import { Dialog, LinkButton, Setting, type DialogProps } from './ConnectionControls'
import { Button } from './Control'
import { Markdown } from './Markdown'
import { PageHeading } from './PageHeading'
import { Credentials, Guide, ServiceSetup, type ChangeTarget } from './ServiceSetup'
import '../agents.css'
import '../workflows.css'
import '../connections.css'

type Modal = { slug: string; kind: ChangeTarget | 'disconnect'; method?: string } | { slug: string; kind: 'let'; id: string }
type Row = { service: ListedService }
type Access = (service: ListedService, approval: boolean, connection?: string) => void

export function ConnectionsPane({ isAdmin, headingRef }: { isAdmin: boolean; headingRef?: Ref<HTMLHeadingElement> }) {
  const client = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const [, navigate] = useLocation()
  const search = useSearch()
  const params = new URLSearchParams(search)
  const timezone = useTimezone()
  const services = useQuery({ queryKey: ['services'], queryFn: api.services, refetchOnMount: 'always', refetchOnWindowFocus: 'always' })
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents })
  const servers = useQuery({ queryKey: ['mcpServers'], queryFn: api.mcpServers })
  const signIns = useQuery({ queryKey: ['connections'], queryFn: api.listConnections })
  const [dialog, setDialog] = useState<Modal | null>(null)
  const [address, setAddress] = useState(search)
  if (address !== search) {
    setAddress(search)
    setDialog(null)
  }
  const pending = useRef(new Map<string, Connection[]>())
  const rows = (services.data ?? []).map(service => serviceState(service, isAdmin, timezone,
    agents.data?.filter(agent => agent.services.includes(service.slug)).map(agent => agent.name)))
    .sort((a, b) => a.title.localeCompare(b.title))
  const current = rows.find(row => row.slug === params.get('service'))
  const selected = rows.find(row => row.slug === dialog?.slug)
  const setup = params.get('view') === 'connect' && current && (current.canSetup || current.canContinue)
  const refresh = () => client.invalidateQueries({
    predicate: query => ['services', 'connections', 'appSettingChoices', 'appSettings', 'mcpServers', 'agentServices'].includes(String(query.queryKey[0])),
  })
  const change = useMutation({ mutationFn: ({ write }: { write: () => Promise<unknown> }) => write(), networkMode: 'always' })
  const busy = change.isPending
  function open(modal: Modal) {
    change.reset()
    setDialog(modal)
  }
  const finish = useEffectEvent(async ({ slug, reason }: { slug: string; reason: string | null }) => {
    const before = pending.current.get(slug) ?? rows.find(row => row.slug === slug)?.live
    pending.current.delete(slug)
    await refresh()
    const result = client.getQueryData<Service[]>(['services'])?.find(row => row.slug === slug)
    if (!result) return
    const { title } = result
    if (reason) {
      showMessage({ role: 'alert', text: `**${title}** did not connect: ${reason}${/[.!?]$/.test(reason) ? '' : '.'}` })
      return
    }
    const updated = serviceState(result, isAdmin, timezone)
    if (updated.needsApproval) {
      pending.current.set(slug, updated.live)
      return
    }
    refreshInbox(client)
    const account = before && updated.live.find(one => !before.some(old => old.id === one.id && old.connectedAt === one.connectedAt))
    const name = account && connectionIdentity(account)
    const destination = setup && current?.slug === slug ? servicePath(slug) : undefined
    if (destination) navigate(destination, { replace: true })
    showMessage({ role: 'status', text: `**${title}** is connected${name ? ` as ${name}` : ''}.` }, destination)
    if (account && result.signInApps.length && !result.signInApps.some(app => account.apps.includes(app))) {
      if (destination) setAddress(destination.slice(destination.indexOf('?') + 1))
      open({ kind: 'let', slug, id: account.id })
    }
  })
  useEffect(() => {
    const channel = new BroadcastChannel('druks-service-connect')
    channel.onmessage = event => void finish(event.data)
    return () => channel.close()
  }, [])

  function consent(service: ListedService, approval: boolean, connection?: string) {
    const { slug, installUrl } = service
    pending.current.set(slug, service.live)
    const again = connection ? `?connection=${encodeURIComponent(connection)}` : ''
    const start = approval && installUrl ? installUrl : `/api/oauth/${encodeURIComponent(slug)}/connect${again}`
    // The provider's page opens in a tab, and the callback page tells this one. With no tab, this page goes there.
    if (!window.open(start, '_blank')) window.location.assign(start)
  }
  function connect(service: ListedService) {
    if (service.canSignIn) consent(service, false)
    else {
      change.reset()
      navigate(`${servicePath(service.slug)}&view=connect`)
    }
  }
  function save(service: ListedService, values: Record<string, string>, method: string) {
    const { slug } = service
    change.mutate({ write: () => api.connectService(slug, values) }, {
      onSuccess: async () => {
        await refresh()
        setDialog(null)
        const result = client.getQueryData<Service[]>(['services'])?.find(row => row.slug === slug)
        const approve = result?.installUrl && method !== 'api_key' && (result.connectedMethod === 'api_key' || serviceState(result, isAdmin, timezone).needsApproval)
        const personal = serviceSteps(service, method).includes('personal')
        let destination: string | undefined
        if (!setup && (approve || (personal && service.connectedMethod === 'api_key'))) destination = `${servicePath(slug)}&view=connect`
        if (setup && !approve && !personal) destination = servicePath(slug)
        if (destination) navigate(destination, { replace: true })
        const text = setup && destination ? `**${service.title}** is connected.` : 'Saved.'
        showMessage({ role: 'status', text }, destination)
      },
    })
  }
  function disconnect(service: ListedService, account?: Connection) {
    const write = () => account ? api.disconnectConnection(account.id) : api.disconnectService(service.slug)
    change.mutate({ write }, {
      onSuccess: async () => {
        await refresh()
        refreshInbox(client)
        setDialog(null)
        const text = account ? `${accountName(account)} is disconnected.` : `**${service.title}** is disconnected.`
        showMessage({ role: 'status', text })
      },
    })
  }
  function permissions(service: ListedService, account: Connection, offer = false) {
    return service.signInApps.map(app => {
      const label = declarerLabel(app)
      return <label key={app} className="service-permission">
        <input type="checkbox" className="druks-checkbox" disabled={busy || Boolean(account.revokedAt)} checked={account.apps.includes(app)}
          onChange={() => change.mutate({ write: () => toggleApp(service, account, app) }, {
            onSuccess: refresh,
            onError: error => {
              if (!dialog) showMessage({ role: 'alert', text: `**${service.title}** did not change. ${error.message}` })
            },
          })} />
        <span>Let {label} use it{offer && ' too'}
          <small>{offer && 'It then works for you when you are away. '}{service.sharedApps.includes(app) && `The people who use ${label} see its items.`}</small>
        </span>
      </label>
    })
  }
  function repair(service: ListedService, { action, connection }: Problem) {
    if (!action) return
    if (action === 'personal' || action === 'approve') return <Button size="compact" disabled={busy} onClick={() => consent(service, action === 'approve', connection)}>Reconnect</Button>
    const labels = { key: 'Change the key', webhook: 'Change the webhook secret', change: 'Change' }
    return <Button size="compact" onClick={() => open({ slug: service.slug, kind: action })}>{labels[action]}</Button>
  }
  const form = { busy, error: change.error?.message, onClose: () => { change.reset(); setDialog(null) } }
  const account = dialog?.kind === 'let' && selected?.live.find(one => one.id === dialog.id)
  const attention = rows.flatMap(service => service.problems.map(problem => ({ service, problem })))
  // A sign-in outlives its service when an admin turns the service off, and no page of a service shows it.
  // One that the provider ended has a notice in the Inbox, which the disconnect closes.
  const orphans = services.data ? (signIns.data ?? []).filter(one => (!one.revokedAt || one.revokedReason === 'invalid_grant') &&
    one.audience === `service:${one.provider}` && !services.data.some(service => service.slug === one.provider)) : []
  return <div className="connection-page services">
    {!current && <PageHeading title="Connections" icon={<LinkIcon aria-hidden="true" />} headingRef={headingRef} titleTabIndex={-1}
      description="The services that your agents and workflows use." />}
    {services.isPending && <p role="status">Loading connections…</p>}
    {services.isError && <p role="alert">Could not load connections. <Button onClick={() => void services.refetch()}>Try again</Button></p>}
    {services.isSuccess && !rows.length && <div className="druks-empty-state agents-empty">
      <h2>No services yet</h2><p>A service shows here when an app or a workflow uses it.</p>
    </div>}
    {!current && attention.length > 0 && <section className="wf-group" aria-label="Needs attention">
      <header className="wf-group-head"><h2>Needs attention <span>{attention.length}</span></h2></header>
      <ul className="wf-attention">{attention.map(({ service, problem }, index) => {
        const tone = problem.warning ? 'waits' : 'failed'
        const Icon = problem.warning ? TriangleAlert : CircleX
        return <li key={index}>
          <div className="service-mark"><Logo service={service} /><span className={`wf-mark wf-mark--${tone}`}><Icon size={12} aria-hidden="true" /></span></div>
          <div><Link className="wf-name" href={servicePath(service.slug)}><strong>{service.title}</strong></Link>
            <p className={`wf-what wf-what--${tone}`}><b>{problem.status}</b> · {problem.text}</p></div>
          {repair(service, problem)}
        </li>
      })}</ul>
    </section>}
    {!current && ['Connected', 'Not connected'].map(group => {
      const members = rows.filter(row => row.group === group)
      const connected = group === 'Connected'
      return members.length > 0 && <section key={group} className="wf-group" aria-label={group}>
        <header className="wf-group-head"><h2>{group} <span>{members.length}</span></h2></header>
        <div className="wf-table-box"><table className="wf-table" aria-label={group}>
          <colgroup><col /><col /><col /><col /></colgroup>
          <thead><tr><th scope="col">Service</th><th scope="col">{connected ? 'Account' : 'What is left'}</th><th scope="col">Used by</th><th scope="col"><span className="wf-hidden">Open</span></th></tr></thead>
          <tbody>{members.map(service => <tr key={service.slug}>
            <th scope="row"><div className="connection-product"><Logo service={service} />
              <div><Link className="wf-name" href={servicePath(service.slug)}>{service.title}</Link>
                <span className="wf-does"><ReactMarkdown allowedElements={[]} unwrapDisallowed>{service.description}</ReactMarkdown></span></div>
            </div></th>
            <td><span className="wf-line">{connected ? service.account : service.left}</span>
              {!connected && service.note && <span className="wf-sub">{service.note}</span>}</td>
            <td><span className="wf-line">{service.users[0]}{service.users.length > 1 && ` and ${service.users.length - 1} more`}</span></td>
            <td>{!connected && (service.canSetup || service.canSignIn)
              ? <Button size="compact" disabled={busy} onClick={() => connect(service)}>Connect</Button>
              : <ChevronRight size={16} aria-hidden="true" />}</td>
          </tr>)}</tbody>
        </table></div>
      </section>
    })}
    {!current && orphans.length > 0 && <section className="wf-group" aria-label="Services that are off">
      <header className="wf-group-head"><h2>Services that are off <span>{orphans.length}</span></h2></header>
      <div className="wf-table-box"><table className="wf-table" aria-label="Services that are off">
        <colgroup><col /><col /><col /><col /></colgroup>
        <thead><tr><th scope="col">Service</th><th scope="col">Account</th><th scope="col">Used by</th><th scope="col"><span className="wf-hidden">Disconnect</span></th></tr></thead>
        <tbody>{orphans.map(one => <tr key={one.id}>
          <th scope="row"><div className="connection-product"><span aria-hidden="true" className="service-logo">{one.provider.charAt(0).toUpperCase()}</span>
            <div><span className="wf-name">{workflowLabel(one.provider)}</span><span className="wf-does">{one.revokedAt ? 'The service ended the sign-in.' : 'You are still signed in.'}</span></div>
          </div></th>
          <td><span className="wf-line">{accountName(one)}</span></td>
          <td><span className="wf-line">Nothing</span></td>
          <td><Button size="compact" disabled={busy} onClick={() => change.mutate({ write: () => api.disconnectConnection(one.id) }, {
            onSuccess: async () => { await refresh(); showMessage({ role: 'status', text: `${accountName(one)} is disconnected.` }) },
            onError: error => showMessage({ role: 'alert', text: `${accountName(one)} did not disconnect. ${error.message}` }),
          })}>Disconnect</Button></td>
        </tr>)}</tbody>
      </table></div>
    </section>}
    {current && <div className="service-page" key={current.slug}>
      <nav className="nv-path" aria-label="Path"><Link href={connectionsPath}>Connections</Link><span aria-hidden="true">/</span>{current.title}</nav>
      <header className="connection-server-heading">
        <Logo service={current} />
        <div><h1 ref={headingRef} tabIndex={-1}>{setup && 'Connect '}{current.title}</h1>
          {setup && <SetupSummary service={current} />}
          {/* A link in a description starts a step of the setup, which only an admin does. */}
          {!setup && isAdmin && <Markdown source={current.description} />}
          {!setup && !isAdmin && <p><ReactMarkdown allowedElements={[]} unwrapDisallowed>{current.description}</ReactMarkdown></p>}</div>
        {!setup && current.canDisconnect && <Button size="compact" onClick={() => open({ kind: 'disconnect', slug: current.slug })}>Disconnect</Button>}
      </header>
      {setup ? <ServiceSetup service={current} consent={consent} busy={busy} error={!dialog ? change.error?.message : undefined}
        save={(values, method) => save(current, values, method)} change={method => open({ kind: 'change', slug: current.slug, method })} /> : <>
        {current.problems.map((problem, index) => {
          const Icon = problem.warning ? TriangleAlert : CircleX
          return <div key={index} role="alert" className={problem.warning ? 'connection-warning service-caution' : 'connection-warning'}>
            <Icon size={18} aria-hidden="true" /><span><strong>{problem.status}.</strong> {problem.text}</span>{repair(current, problem)}
          </div>
        })}
        {current.canSignIn && !current.peopleOnly && !current.accounts.length && !current.usesCompanyLogin &&
          <p>{current.title} is set up for everyone. Next, connect your own account.</p>}
        <div className="nv-prefs">
          {current.isOauth && <Setting title={current.accounts.length > 1 ? 'Your accounts' : 'Your account'} description="Your chats and your agents use it.">
            {!current.accounts.length && <span>{current.usesCompanyLogin ? "The company's account. Your chats use it." : 'Not connected'}</span>}
            {current.accounts.map(one => <div className="connection-value service-account" key={one.id}>
              {accountName(one)}
              <small>{one.revokedAt ? 'Signed out' : `Connected on ${connectionDate(one.connectedAt, timezone)}`}
                {current.accounts.length > 1 && one === current.live[0] && '. Chat and agents use this one.'}</small>
              {permissions(current, one)}
            </div>)}
            {current.canSignIn && <div className="connection-account-actions">
              {current.accounts.length ? <LinkButton disabled={busy} onClick={() => consent(current, false)}>
                {current.multipleAccounts ? 'Connect another account' : 'Use another account'}
              </LinkButton> : <LinkButton disabled={busy} onClick={() => consent(current, false)}>Connect</LinkButton>}
            </div>}
            {!current.canSignIn && !current.showCompany && current.left}
          </Setting>}
          {current.showCompany && <Company service={current} isAdmin={isAdmin} consent={consent} change={() => open({ kind: 'change', slug: current.slug })} connect={() => connect(current)} />}
          {current.users.length > 0 && <Setting title="Used by" description={`Each one stops when ${current.title} stops.`}>{current.users.join(', ')}</Setting>}
        </div>
      </>}
    </div>}
    {selected && dialog && dialog.kind !== 'disconnect' && dialog.kind !== 'let' &&
      <Credentials {...form} target={dialog.kind} startMethod={dialog.method} service={selected} save={(values, method) => save(selected, values, method)} />}
    {selected && dialog?.kind === 'disconnect' && <Disconnect {...form} service={selected}
      servers={servers.data?.filter(server => server.service === selected.slug).map(server => server.name) ?? []}
      disconnect={one => disconnect(selected, one)} />}
    {selected && account && <Dialog {...form} title={`${accountName(account)} is connected`} submit="Done" done onSubmit={form.onClose}>
      <p>Your agents and your chats can use it now.</p>{permissions(selected, account, true)}
    </Dialog>}
  </div>
}

function Logo({ service }: Row) {
  const [failed, setFailed] = useState<string | null>(null)
  return <span aria-hidden="true" className="service-logo">{service.logo && failed !== service.logo
    ? <img src={service.logo} alt="" onError={() => setFailed(service.logo)} />
    : service.title.charAt(0)}</span>
}

function SetupSummary({ service }: Row) {
  if (service.managed) return <p>{service.managedBy || 'An admin'} set up the app. One step is left.</p>
  if (service.hasKeyOrSignIn && !service.isSetUp) return <p>Use one API key for everyone, or let each person sign in.</p>
  if (service.company === 'Key' && service.sharedMethods.length < 2) return <p>One key for everyone. You do this once.</p>
  return <p>You do this once for everyone.{service.isOauth && ' Then each person connects their own account.'}</p>
}

function Company({ service, isAdmin, change, connect, consent }: Row & { isAdmin: boolean; change: () => void; connect: () => void; consent: Access }) {
  const timezone = useTimezone()
  const { company, grant, title, peopleCount, managed, connectedAt, peopleOnly } = service
  const people = peopleCount === 1 ? '1 person is signed in' : `${peopleCount} people are signed in`
  // A fact is a text, a list of texts, or texts by their IDs.
  const facts = Object.entries(service.facts)
    .map(([key, value]) => ({ key, text: typeof value === 'string' ? value : Object.values(value ?? {}).join(', ') }))
    .filter(({ key, text }) => text && !/(^|_)id$/i.test(key) && !service.fields.some(field => field.name === key))
  return <Setting title={company} description={peopleOnly ? `The app at ${title} that people sign in through. An admin set it up once.` : 'Everyone uses it, and so do workflows that no person starts.'}>
    {peopleOnly && service.isSetUp && people}
    {grant && !grant.revokedAt && connectionIdentity(grant)}
    {!service.connected && !peopleOnly && 'Not connected'}
    {isAdmin && !peopleOnly && service.isOauth && service.isSetUp && <small>{people}</small>}
    {facts.length > 0 && <small>{facts.map(({ key, text }) => `${workflowLabel(key)}: ${text}`).join(' · ')}</small>}
    {managed && <small>{service.managedBy || 'An admin'} set this up</small>}
    {!managed && connectedAt && <small>{peopleOnly || !service.connected ? 'Set up' : 'Connected'} on {connectionDate(connectedAt, timezone)}</small>}
    {!service.isSetUp && !service.canSetup && service.left}
    <div className="connection-account-actions">
      {service.canSetup && !service.canSignIn && !service.problems.length && <LinkButton onClick={connect}>Connect</LinkButton>}
      {service.canAccess && !service.needsApproval && <LinkButton onClick={() => consent(service, true)}>Change access at {title} <ExternalLink size={14} aria-hidden="true" /></LinkButton>}
      {service.canChange && <LinkButton onClick={change}>Change</LinkButton>}
      {service.canChange && <Guide service={service} />}
    </div>
  </Setting>
}

function Disconnect({ service, servers, disconnect, ...form }: Row & DialogProps & {
  servers: string[]; disconnect: (one?: Connection) => void
}) {
  const { title, peopleCount } = service
  const choices = service.accounts.map(one => {
    const users = one.revokedAt ? [] : accountUsers(one, service.live)
    const text = users.length ? `${stops(users)} using it.` : 'Nothing uses it now.'
    return { id: one.id, name: accountName(one), text }
  })
  const loss: string[] = []
  if (service.canChange) {
    loss.push(`${stops(service.users)}.`)
    if (peopleCount) loss.push(peopleCount === 1 ? '1 person is signed out.' : `${peopleCount} people are signed out.`)
    for (const name of servers) loss.push(`The MCP server ${name} signs out too.`)
    loss.push(service.company === 'Key' ? 'Druks deletes the key.' : `Druks deletes the secret. The app stays at ${title}.`)
    choices.push({ id: 'everyone', name: `${title} for everyone`, text: loss.join(' ') })
  }
  const first = choices[0]
  const [selected, setSelected] = useState(first?.id)
  if (!first) return null
  const single = choices.length === 1
  const everyone = selected === 'everyone'
  return <Dialog {...form} title={`Disconnect ${single ? first.name : title}?`} danger
    submit={everyone ? 'Disconnect for everyone' : 'Disconnect'} disabled={!choices.some(choice => choice.id === selected)}
    onSubmit={() => disconnect(service.accounts.find(one => one.id === selected))}>
    {single && everyone && <ul>{loss.map((line, index) => <li key={index}>{line}</li>)}</ul>}
    {single && !everyone && <p>{first.text} Other people keep their accounts.</p>}
    {!single && <div role="radiogroup" aria-label="What to disconnect" className="connection-choice">
        {choices.map(({ id, name, text }) => {
          const Icon = id === 'everyone' ? Users : User
          return <label key={id} className="druks-choice-card">
            <input type="radio" name="account" checked={selected === id} onChange={() => setSelected(id)} disabled={form.busy} />
            <Icon size={20} aria-hidden="true" />
            <span className="druks-choice-card__title">{name}</span><span className="druks-choice-card__text">{text}</span>
          </label>
        })}
      </div>}
  </Dialog>
}
