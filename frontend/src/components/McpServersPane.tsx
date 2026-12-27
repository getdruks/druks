import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronRight, CircleX, Plus, Server } from 'lucide-react'
import { Fragment, useContext, useEffect, useEffectEvent, useState, type ComponentProps, type ReactNode, type Ref } from 'react'
import { Link, useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { McpServer, McpServerDirectoryEntry } from '../api/types'
import {
  accountUse, mcpPath, productFor, removalSummary, serverState, signInDay,
  type IdentityMode, type ListedServer, type Product,
} from '../lib/mcpServers'
import { useTimezone } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import { Button, Select } from './Control'
import {
  AutomaticClientDialog, ClientDialog, CustomServerDialog, DisconnectDialog, KeyDialog, PermissionsDialog,
  RemoveDialog, WhoseAccountDialog,
} from './McpServerDialogs'
import { PageHeading } from './PageHeading'
import { SearchField } from './SearchField'
import '../agents.css'
import '../browsers.css'
import '../workflows.css'
import '../mcp.css'

type Heading = { headingRef?: Ref<HTMLHeadingElement> }
type ServerDialog = 'key' | 'permissions' | 'client' | 'automatic' | 'disconnect' | 'remove'
type Dialog =
  | { kind: 'who'; product: Product }
  | { kind: 'custom' }
  | { kind: ServerDialog; server: ListedServer }
type Change = { write: () => Promise<unknown>; status?: string }

const serverPath = (name: string) => `${mcpPath}?server=${encodeURIComponent(name)}`

// A browser blocks a tab that opens after a request, so the tab opens in the click and waits.
function openTab(status: string) {
  const tab = window.open('', '_blank')
  if (tab) {
    const message = tab.document.createElement('p')
    message.setAttribute('role', 'status')
    message.textContent = status
    tab.document.title = status
    tab.document.body.replaceChildren(message)
  }
  return tab
}

export function McpServersPane({ isAdmin, headingRef }: Heading & { isAdmin: boolean }) {
  const client = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const [, navigate] = useLocation()
  const search = useSearch()
  const params = new URLSearchParams(search)
  const selected = params.get('server')
  const adding = isAdmin && params.get('view') === 'add'
  const servers = useQuery({ queryKey: ['mcpServers'], queryFn: api.mcpServers, refetchOnMount: 'always', refetchOnWindowFocus: 'always' })
  const directory = useQuery({ queryKey: ['mcpServerDirectory'], queryFn: api.mcpServerDirectory, staleTime: Infinity })
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents })
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [dialogAddress, setDialogAddress] = useState(search)
  if (dialogAddress !== search) {
    setDialogAddress(search)
    setDialog(null)
  }

  function listed(server: McpServer): ListedServer {
    return {
      ...server,
      ...productFor(server, directory.data ?? []),
      ...serverState(server, isAdmin),
      agents: agents.data?.filter(agent => agent.services.includes(server.service ?? server.name)) ?? null,
    }
  }

  const rows = (servers.data ?? []).filter(server => isAdmin || server.isEnabled).map(listed)
  const current = rows.find(row => row.name === selected)
  const scopes = useQuery({
    queryKey: ['mcpServerScopes', current?.name],
    queryFn: current ? () => api.mcpServerScopes(current.name) : skipToken,
    enabled: isAdmin && Boolean(current?.managesOauth) && (Boolean(current?.scopes) || dialog?.kind === 'permissions'),
    retry: false,
  })

  const refresh = () => client.invalidateQueries({
    predicate: query => ['mcpServers', 'connections', 'agentServices'].includes(String(query.queryKey[0])),
  })
  const change = useMutation({
    mutationFn: ({ write }: Change) => write(),
    onSuccess: refresh,
    // Offline, a change fails at once. By default it waits and runs later.
    networkMode: 'always',
  })
  const busy = change.isPending
  const status = busy ? change.variables.status : undefined

  const finishConsent = useEffectEvent(async ({ name, reason }: { name: string; reason: string | null }) => {
    await refresh()
    const server = client.getQueryData<McpServer[]>(['mcpServers'])?.find(row => row.name === name)
    if (!server) return
    const { title, accountName } = listed(server)
    if (reason) {
      showMessage({ role: 'alert', text: `**${title}** did not connect: ${reason}.` })
    } else {
      const account = accountName ? ` as ${accountName}` : ''
      const next = isAdmin ? ' Chat can use it now, and you can add it to an agent.' : ''
      showMessage({ role: 'status', text: `**${title}** is connected${account}.${next}` })
    }
  })

  useEffect(() => {
    const channel = new BroadcastChannel('druks-mcp-connect')
    channel.onmessage = event => void finishConsent(event.data)
    return () => channel.close()
  }, [])

  function open(next: Dialog) {
    change.reset()
    setDialog(next)
  }

  function save(write: () => Promise<unknown>, saved: string, destination?: string) {
    change.mutate({ write }, {
      onSuccess: () => {
        setDialog(null)
        if (destination) navigate(destination, { replace: true })
        showMessage({ role: 'status', text: saved }, destination)
      },
    })
  }

  function toggle({ name, title }: ListedServer, isEnabled: boolean) {
    change.mutate({ write: () => api.setMcpServerEnabled(name, isEnabled) }, {
      onSuccess: () => showMessage({ role: 'status', text: `${title} is ${isEnabled ? 'on.' : 'off. New runs do not get its tools.'}` }),
      onError: error => showMessage({ role: 'alert', text: `**${title}** did not change. ${error.message}` }),
    })
  }

  async function beginConsent(name: string, mode: IdentityMode) {
    if (!isAdmin) return api.connectPersonalMcpServer(name)
    if (!rows.some(row => row.name === name)) {
      const added = await api.addDirectoryMcpServer(name)
      client.setQueryData<McpServer[]>(['mcpServers'], (known = []) => [...known, added])
    }
    return api.connectMcpServer(name, mode)
  }

  function consent({ name, title }: Product, mode: IdentityMode) {
    const status = `Preparing sign-in for ${title}…`
    const tab = openTab(status)
    async function write() {
      try {
        const { authorizationUrl } = await beginConsent(name, mode)
        const { location } = tab ?? window
        location.assign(authorizationUrl)
      } catch (error) {
        tab?.close()
        throw error
      }
    }
    change.mutate({ write, status }, {
      onSuccess: () => {
        setDialog(null)
        if (adding) navigate(mcpPath, { replace: true })
      },
      onError: error => {
        if (!dialog) showMessage({ role: 'alert', text: `**${title}** did not connect. ${error.message}` })
      },
    })
  }

  function connect(server: ListedServer) {
    if (server.key) open({ kind: 'key', server })
    else if (server.asksWhoseAccount) open({ kind: 'who', product: server })
    else consent(server, server.own ? 'per_user' : 'shared')
  }

  function addOauth(name: string, url: string) {
    async function write() {
      const added = await api.createMcpServer({ name, url, is_oauth: true })
      setDialog({ kind: 'who', product: listed(added) })
    }
    change.mutate({ write }, {
      onSuccess: () => showMessage({ role: 'status', text: `${name} is added. It is off until you connect it.` }),
    })
  }

  const isLoaded = servers.data && !directory.isPending && !agents.isPending
  const form = { busy, error: change.error?.message, onClose: () => setDialog(null) }
  // A disabled button cannot take the focus back from the dialog that it opened.
  const locked = busy && !dialog
  const add = isAdmin && (
    <Link className="druks-button druks-button--primary druks-button--compact" href={`${mcpPath}?view=add`}>
      <Plus size={16} aria-hidden="true" />Add server
    </Link>
  )

  return (
    <div className="mcp-page">
      {status && !dialog && <p role="status">{status}</p>}
      {!current && !adding && <PageHeading
        title="MCP" headingRef={headingRef} titleTabIndex={-1}
        icon={<Server aria-hidden="true" />}
        description="Each server gives your agents the tools of another product."
        actions={rows.length > 0 && add}
      />}
      {!isLoaded && !servers.isError && <p role="status">Loading MCP…</p>}
      {servers.isError && <p role="alert">Could not load MCP. <Button onClick={() => void servers.refetch()}>Try again</Button></p>}
      {isLoaded && adding && <AddServer
        headingRef={headingRef} busy={locked}
        products={directory.data?.filter(item => !rows.some(row => row.name === item.name))}
        retry={() => void directory.refetch()}
        custom={() => open({ kind: 'custom' })}
        pick={product => open({ kind: 'who', product })}
      />}
      {isLoaded && !adding && current && <ServerPage
        server={current} headingRef={headingRef} isAdmin={isAdmin} busy={locked}
        advertised={scopes.data?.advertised ?? []}
        connect={() => connect(current)} toggle={isEnabled => toggle(current, isEnabled)}
        open={kind => open({ kind, server: current })}
      />}
      {isLoaded && !adding && !current && <ServerList rows={rows} connect={connect} busy={locked} add={add} />}
      {dialog?.kind === 'who' && <WhoseAccountDialog {...form} status={status}
        product={dialog.product} server={rows.find(row => row.name === dialog.product.name)}
        connect={mode => consent(dialog.product, mode)} />}
      {dialog?.kind === 'custom' && <CustomServerDialog {...form} save={save} addOauth={addOauth} />}
      {dialog?.kind === 'key' && <KeyDialog {...form} save={save} server={dialog.server} />}
      {dialog?.kind === 'permissions' && <PermissionsDialog {...form} save={save} server={dialog.server} scopes={scopes} />}
      {dialog?.kind === 'client' && <ClientDialog {...form} save={save} server={dialog.server} />}
      {dialog?.kind === 'automatic' && <AutomaticClientDialog {...form} save={save} server={dialog.server} />}
      {dialog?.kind === 'disconnect' && <DisconnectDialog {...form} save={save} server={dialog.server} />}
      {dialog?.kind === 'remove' && <RemoveDialog {...form} save={save} server={dialog.server} />}
    </div>
  )
}

interface ListProps {
  rows: ListedServer[]
  busy: boolean
  connect: (row: ListedServer) => void
}

function ServerList({ rows, busy, connect, add }: ListProps & { add: ReactNode }) {
  if (!rows.length) return (
    <div className="druks-empty-state agents-empty">
      <h2>No servers yet</h2>
      {add && <p>Add a product that has an MCP server, and give its tools to your agents.</p>}
      {add}
    </div>
  )

  return ['Needs attention', 'On', 'Off'].map(group => {
    const members = rows.filter(row => row.group === group)
    const list = { rows: members, busy, connect }
    return members.length > 0 && (
      <section key={group} className="wf-group" aria-label={group}>
        <header className="wf-group-head"><h2>{group} <span>{members.length}</span></h2></header>
        {group === 'Needs attention' ? <AttentionList {...list} /> : <ServerTable {...list} isOn={group === 'On'} />}
      </section>
    )
  })
}

function ActionButton({ row, busy, connect }: { row: ListedServer } & Omit<ListProps, 'rows'>) {
  return <Button size="compact" disabled={busy} aria-label={`${row.action} ${row.title}`} onClick={() => connect(row)}>{row.action}</Button>
}

function AttentionList({ rows, busy, connect }: ListProps) {
  return (
    <ul className="wf-attention">
      {rows.map(row => (
        <li key={row.name}>
          <span className="wf-mark wf-mark--failed" aria-hidden="true"><CircleX size={18} /></span>
          <div>
            <Link className="wf-name" href={serverPath(row.name)}><strong>{row.title}</strong></Link>
            <p className="wf-what wf-what--failed"><b>{row.status}</b> · {row.warning}</p>
          </div>
          {row.action && <ActionButton row={row} busy={busy} connect={connect} />}
        </li>
      ))}
    </ul>
  )
}

function agentNames({ agents, isEnabled }: ListedServer) {
  if (!agents) return 'Unavailable'
  return agents.map(agent => agent.name).join(', ') || (isEnabled && 'None')
}

function ServerTable({ rows, busy, connect, isOn }: ListProps & { isOn: boolean }) {
  return (
    <div className="wf-table-box">
      <table className="wf-table" aria-label={isOn ? 'Servers that are on' : 'Servers that are off'}>
        <colgroup><col /><col /><col /><col /></colgroup>
        <thead className={isOn ? undefined : 'wf-hidden'}>
          <tr><th scope="col">Server</th><th scope="col">Account</th><th scope="col">Agents</th><th scope="col"><span className="wf-hidden">Open</span></th></tr>
        </thead>
        <tbody>
          {rows.map(row => (
            <tr key={row.name}>
              <th scope="row">
                <div className="mcp-product">
                  <span className="br-letter" aria-hidden="true">{row.title[0]}</span>
                  <div>
                    <Link className="wf-name" href={serverPath(row.name)}>{row.title}</Link>
                    <span className="wf-does">{row.description ?? row.address}</span>
                  </div>
                </div>
              </th>
              <td><span className="wf-line">{row.status}</span>{isOn && <span className="wf-sub">{row.usage}</span>}</td>
              <td><span className="wf-line">{agentNames(row)}</span></td>
              <td>{isOn && row.action ? <ActionButton row={row} busy={busy} connect={connect} /> : <ChevronRight size={16} aria-hidden="true" />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function permissionCount(scopes: string[] | null, advertised: string[]) {
  if (!scopes) return 'All'
  if (!advertised.length) return scopes.length
  return `${scopes.length} of ${new Set([...advertised, ...scopes]).size}`
}

function ServerPage({ server, headingRef, isAdmin, busy, advertised, connect, toggle, open }: Heading & {
  server: ListedServer; isAdmin: boolean; busy: boolean; advertised: string[]
  connect: () => void; toggle: (isEnabled: boolean) => void; open: (kind: ServerDialog) => void
}) {
  const timeZone = useTimezone()
  const { title, agents, key, hasToken, clientId, accountName, signedOutAt, connectedAt } = server
  const accounts = useQuery({ queryKey: ['accounts'], queryFn: api.accounts, enabled: isAdmin && server.own })
  const defaultUsername = accounts.data?.find(account => account.isDefault)?.username
  const needsAttention = server.group === 'Needs attention'
  const fileName = server.service ?? server.name
  const fix = server.action && <Button size="compact" disabled={busy} onClick={connect}>{server.action}</Button>

  return (
    <>
      <Path title={title} />
      <header className="mcp-server-heading">
        <span className="br-letter" aria-hidden="true">{title[0]}</span>
        <div>
          <h1 ref={headingRef} tabIndex={-1}>{title}</h1>
          <p>
            {server.description} <code>{server.address}</code>
            {title.toLowerCase() !== fileName && <> In an App file, its name is <code>{fileName}</code>.</>}
          </p>
        </div>
      </header>
      {needsAttention && (
        <div className="mcp-warning" role="alert">
          <CircleX size={18} aria-hidden="true" />
          <span><b>{server.status}{signedOutAt && ` ${signInDay(signedOutAt, timeZone)}`}.</b> {server.impact}</span>
          {fix}
        </div>
      )}
      <div className="nv-prefs">
        <Setting title="Account" description={accountUse(server, isAdmin, defaultUsername)}>
          <span className={hasToken || signedOutAt ? undefined : 'mcp-inactive'}>{(needsAttention && signedOutAt && accountName) || server.status}</span>
          {key && hasToken && <small>Druks never shows it again</small>}
          {connectedAt && <small>Connected {signInDay(connectedAt, timeZone)}</small>}
          {server.canChange && <div className="mcp-account-actions">
            {!needsAttention && fix}
            {hasToken && <AccountLinks server={server} busy={busy} connect={connect} disconnect={() => open('disconnect')} />}
          </div>}
        </Setting>
        {isAdmin && <>
          <Setting title="Agents" description={`Add ${title} to an agent on the page of the agent. An app written in Python gets every server that is on.`}>
            <span>
              {!agents && 'Unavailable'}
              {agents?.length === 0 && 'None'}
              {agents?.map((agent, index) => (
                <Fragment key={agent.id}>
                  {index > 0 && ', '}<Link href={`/agents/${encodeURIComponent(agent.id)}`}>{agent.name}</Link>
                </Fragment>
              ))}
            </span>
          </Setting>
          <Setting title="On or off" description="Off takes the tools from new runs. The sign-in stays.">
            <Select aria-label="On or off" value={server.isEnabled ? 'on' : 'off'} disabled={busy} onChange={event => toggle(event.target.value === 'on')}>
              <option value="on">On</option><option value="off">Off</option>
            </Select>
          </Setting>
          {server.managesOauth && <>
            <Setting title="Permissions" description={`What agents can do in ${title}. A change starts at the next sign-in.`}>
              <div className="mcp-options">
                {permissionCount(server.scopes, advertised)}
                <LinkButton disabled={busy} aria-label="Change permissions" onClick={() => open('permissions')}>Change</LinkButton>
              </div>
            </Setting>
            <Setting title="OAuth client" description={`Druks registers with ${title} by itself. Set your own client only when ${title} asks for one.`}>
              <div className="mcp-options">
                {clientId ? 'Your own' : 'Automatic'}
                <LinkButton disabled={busy} aria-label="Change OAuth client" onClick={() => open('client')}>Change</LinkButton>
                {clientId && <LinkButton disabled={busy} onClick={() => open('automatic')}>Use automatic</LinkButton>}
              </div>
            </Setting>
          </>}
          {!server.builtin && <Setting title="Remove" description={removalSummary(server)}>
            <span><Button size="compact" disabled={busy} onClick={() => open('remove')}>Remove</Button></span>
          </Setting>}
        </>}
      </div>
    </>
  )
}

function AccountLinks({ server, busy, connect, disconnect }: {
  server: ListedServer; busy: boolean; connect: () => void; disconnect: () => void
}) {
  const { key, serviceLogin, usesServiceSignIn } = server
  return (
    <>
      {(usesServiceSignIn || serviceLogin) && <Link className="druks-action-link" href="/settings/connections?tab=services">Change it in Connections</Link>}
      {!usesServiceSignIn && <LinkButton disabled={busy} onClick={connect}>{key ? 'Replace the key' : 'Use another account'}</LinkButton>}
      {!usesServiceSignIn && !serviceLogin && <LinkButton disabled={busy} onClick={disconnect}>{key ? 'Remove the key' : 'Disconnect'}</LinkButton>}
    </>
  )
}

function LinkButton(props: Omit<ComponentProps<'button'>, 'type' | 'className'>) {
  return <button {...props} type="button" className="druks-action-link" />
}

function Path({ title }: { title: string }) {
  return <nav className="nv-path" aria-label="Path"><Link href={mcpPath}>MCP</Link><span aria-hidden="true">/</span>{title}</nav>
}

function Setting({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return (
    <div className="nv-pref">
      <div><strong>{title}</strong><p>{description}</p></div>
      <div className="mcp-value">{children}</div>
    </div>
  )
}

function AddServer({ headingRef, busy, products, retry, custom, pick }: Heading & {
  busy: boolean; products?: McpServerDirectoryEntry[]; retry: () => void
  custom: () => void; pick: (product: McpServerDirectoryEntry) => void
}) {
  const [search, setSearch] = useState('')
  const query = search.trim().toLowerCase()
  const matches = products?.filter(product =>
    [product.name, product.title, product.description].some(field => field.toLowerCase().includes(query)),
  )
  return (
    <>
      <Path title="Add a server" />
      <PageHeading title="Add a server" headingRef={headingRef} titleTabIndex={-1}
        description="Pick a product, or add a server by its address."
        actions={<Button size="compact" disabled={busy} onClick={custom}>Custom server</Button>}
      />
      {!products && <p role="alert">Could not load products. <Button onClick={retry}>Try again</Button></p>}
      {products && matches && <>
        <div className="mcp-search">
          <SearchField label="Search products" value={search} onChange={setSearch} />
          <span role="status">{query ? `${matches.length} of ${products.length}` : `${products.length} products`}</span>
        </div>
        <div className="mcp-directory">
          {matches.map(product => (
            <button type="button" className="mcp-product" disabled={busy} key={product.name} aria-label={`Add ${product.title}`} onClick={() => pick(product)}>
              <span className="br-letter" aria-hidden="true">{product.title[0]}</span>
              <span><strong>{product.title}</strong><span className="wf-does">{product.description}</span></span>
            </button>
          ))}
        </div>
        {!matches.length && <p>No product has this name. <LinkButton disabled={busy} onClick={custom}>Add it by its address</LinkButton></p>}
      </>}
    </>
  )
}
