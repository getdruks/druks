import { useQuery, type UseQueryResult } from '@tanstack/react-query'
import { User, Users, X } from 'lucide-react'
import { useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import { api } from '../api/client'
import type { McpServerConnection, McpServerScopes } from '../api/types'
import { disconnectEffect, mcpPath, removalEffects, type IdentityMode, type ListedServer, type Product } from '../lib/mcpServers'
import { Button, Field, Select, TextInput } from './Control'

interface DialogProps {
  busy: boolean
  error?: string
  onClose: () => void
}

interface EditProps extends DialogProps {
  save: (write: () => Promise<unknown>, saved: string, destination?: string) => void
}

interface ServerProps extends EditProps {
  server: ListedServer
}

function Dialog({ title, description, children, submit, onSubmit, disabled, danger, extra, busy, error, onClose }: DialogProps & {
  title: string; description?: string; children: ReactNode; submit?: string; onSubmit: () => void
  disabled?: boolean; danger?: boolean; extra?: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    // Only a dialog that closes gives the focus back.
    return () => dialog.close()
  }, [])
  return (
    <dialog ref={ref} className="druks-dialog agents-dialog agents-dialog--small wf-alarm mcp-dialog"
      aria-labelledby={id} onCancel={event => { event.preventDefault(); if (!busy) onClose() }}>
      <header className="agents-dialog-head">
        <div><h2 id={id}>{title}</h2>{description && <p>{description}</p>}</div>
        <Button size="compact" variant="quiet" iconOnly aria-label="Close" disabled={busy} onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <form className="agents-dialog-body" id={`${id}-form`} onSubmit={event => { event.preventDefault(); onSubmit() }}>
        {children}
        {error && <p className="mcp-error" role="alert">{error}</p>}
      </form>
      <footer className="agents-dialog-foot">
        <div><Button size="compact" variant="quiet" disabled={busy} onClick={onClose}>Cancel</Button>{extra}</div>
        {submit && <Button size="compact" type="submit" form={`${id}-form`} variant={danger ? 'danger' : 'primary'} disabled={busy || disabled}>{submit}</Button>}
      </footer>
    </dialog>
  )
}

export function WhoseAccountDialog({ product, server, connect, status, ...form }: DialogProps & {
  product: Product; server?: ListedServer; connect: (mode: IdentityMode) => void; status?: string
}) {
  const { title, usesServiceSignIn } = product
  const [mode, setMode] = useState<IdentityMode>(usesServiceSignIn ? 'per_user' : 'shared')
  const isOff = server && !server.isEnabled
  return (
    <Dialog {...form}
      error={form.error && isOff ? `${title} is off. It did not connect. ${form.error}` : form.error}
      title={`${server ? 'Connect' : 'Add'} ${title}`} description={product.description ?? server?.address}
      submit={`Continue to ${title}`} onSubmit={() => connect(mode)}>
      <div className="mcp-choice" role="radiogroup" aria-labelledby="whose-account">
        <strong id="whose-account">Whose account do agents use?</strong>
        {!usesServiceSignIn && <label className="druks-choice-card">
          <input type="radio" name="account" checked={mode === 'shared'} onChange={() => setMode('shared')} disabled={form.busy} />
          <Users size={20} aria-hidden="true" />
          <span className="druks-choice-card__title">One account for everyone</span>
          <span className="druks-choice-card__text">You sign in now. Workflows that no person starts use it too.</span>
        </label>}
        <label className="druks-choice-card">
          <input type="radio" name="account" checked={mode === 'per_user'} onChange={() => setMode('per_user')} disabled={form.busy} />
          <User size={20} aria-hidden="true" />
          <span className="druks-choice-card__title">Each person’s own account</span>
          <span className="druks-choice-card__text">{usesServiceSignIn
            ? 'Each person signs in. The workflows of a person who does not, fail.'
            : `Each person signs in. For a person who does not, agents work without ${title}.`}</span>
        </label>
      </div>
      {status && <p role="status">{status}</p>}
    </Dialog>
  )
}

interface Key {
  method: string
  header: string
  value: string
}

const isComplete = ({ method, header, value }: Key) => Boolean(value.trim() && (method !== 'header' || header.trim()))

const keyHeaders = ({ method, header, value }: Key): Record<string, string> =>
  method === 'header' ? { [header.trim()]: value.trim() } : { Authorization: `Bearer ${value.trim()}` }

function MethodFields({ credential, onChange, children }: { credential: Key; onChange: (next: Key) => void; children?: ReactNode }) {
  const { method, header } = credential
  return (
    <>
      <Field label="Sign-in">
        <Select aria-label="Sign-in" value={method} onChange={event => onChange({ ...credential, method: event.target.value })}>
          {children}
          <option value="key">A key</option>
          <option value="header">A key in a header of its own</option>
        </Select>
      </Field>
      {method === 'header' && <Field label="Header">
        <TextInput aria-label="Header" placeholder="X-Api-Key" value={header} onChange={event => onChange({ ...credential, header: event.target.value })} />
      </Field>}
    </>
  )
}

function KeyField({ own, help, credential, onChange }: { own: boolean; help: string; credential: Key; onChange: (next: Key) => void }) {
  const label = own ? 'Your key' : 'Key'
  return (
    <Field label={label} help={help}>
      <TextInput aria-label={label} type="password" autoComplete="new-password" value={credential.value}
        onChange={event => onChange({ ...credential, value: event.target.value })} />
    </Field>
  )
}

export function KeyDialog({ server, save, ...form }: ServerProps) {
  const { name, title, own, usage, keyHeader } = server
  // Authorization takes more than one scheme, and the saved key does not show which.
  const isHeaderKnown = Boolean(keyHeader) && keyHeader?.toLowerCase() !== 'authorization'
  const [credential, setCredential] = useState<Key>({ method: isHeaderKnown ? 'header' : 'key', header: keyHeader ?? '', value: '' })
  const setHeaders = own ? api.setPersonalMcpServerHeaders : api.setMcpServerHeaders
  return (
    <Dialog {...form} title={`Key for ${title}`} description={`${usage}.`} submit="Save" disabled={!isComplete(credential)}
      onSubmit={() => save(() => setHeaders(name, keyHeaders(credential)), `${title} has its key.`)}>
      {!isHeaderKnown && <MethodFields credential={credential} onChange={setCredential} />}
      <KeyField own={own} credential={credential} onChange={setCredential}
        help={isHeaderKnown ? `Druks sends it in ${keyHeader}, and never shows it again.` : 'Druks never shows it again.'} />
    </Dialog>
  )
}

export function CustomServerDialog({ addOauth, save, ...form }: EditProps & { addOauth: (name: string, url: string) => void }) {
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [own, setOwn] = useState(false)
  const [credential, setCredential] = useState<Key>({ method: 'oauth', header: '', value: '' })
  const url = address.trim()
  const oauth = credential.method === 'oauth'
  const isNamed = /^[a-z][a-z0-9_]*$/.test(name) && Boolean(url)

  function add() {
    if (oauth) {
      addOauth(name, url)
    } else {
      save(
        () => api.createMcpServer({ name, url, secret_headers: keyHeaders(credential), per_user: own }),
        `${name} is added. Chat can use it now, and you can add it to an agent.`, mcpPath,
      )
    }
  }

  return (
    <Dialog {...form} title="Custom server" description="A server that is not in the list, such as one of your own."
      submit={oauth ? 'Continue' : 'Add'} disabled={!isNamed || (!oauth && !isComplete(credential))} onSubmit={add}>
      <Field label="Name" help="Small letters, numbers, and underscores.">
        <TextInput aria-label="Name" autoComplete="off" placeholder="acme_docs" value={name} onChange={event => setName(event.target.value)} />
      </Field>
      <Field label="Address">
        <TextInput aria-label="Address" type="url" placeholder="https://docs.acme.dev/mcp" value={address} onChange={event => setAddress(event.target.value)} />
      </Field>
      <MethodFields credential={credential} onChange={setCredential}>
        <option value="oauth">A sign-in page (OAuth)</option>
      </MethodFields>
      {!oauth && <>
        <Field label="Whose key">
          <Select aria-label="Whose key" value={own ? 'own' : 'shared'} onChange={event => setOwn(event.target.value === 'own')}>
            <option value="shared">One key for everyone</option>
            <option value="own">Each person’s own key</option>
          </Select>
        </Field>
        <KeyField own={own} credential={credential} onChange={setCredential}
          help={own ? 'Each other person sets theirs on the page of the server.' : 'Everyone uses this key.'} />
      </>}
    </Dialog>
  )
}

export function PermissionsDialog({ server, scopes, save, ...form }: ServerProps & { scopes: UseQueryResult<McpServerScopes> }) {
  const { name, title } = server
  const pinned = server.scopes ?? []
  const advertised = scopes.data?.advertised ?? []
  const choices = [...new Set([...advertised, ...pinned])]
  const [selection, setSelection] = useState<string[] | null>(null)
  const selected = selection ?? server.scopes ?? advertised
  const saved = `Saved. Sign in to ${title} again to use the change.`

  function toggle(scope: string) {
    setSelection(selected.includes(scope) ? selected.filter(item => item !== scope) : [...selected, scope])
  }

  return (
    <Dialog {...form} title={`Permissions in ${title}`}
      description={`The names come from ${title}. Leave out what no agent needs.`}
      submit={advertised.length ? 'Save' : undefined} disabled={!selected.length}
      onSubmit={() => save(() => api.setMcpServerScopes(name, selected), saved)}
      extra={choices.length > 0 && <Button size="compact" variant="quiet" disabled={form.busy}
        onClick={() => save(() => api.removeMcpServerScopes(name), saved)}>Use all</Button>}>
      {scopes.isPending && <p role="status">Loading permissions…</p>}
      {scopes.error && <p role="alert">{scopes.error.message} <Button size="compact" onClick={() => void scopes.refetch()}>Try again</Button></p>}
      {scopes.isSuccess && !advertised.length && <p>{title} lists no permissions.</p>}
      {choices.length > 0 && <div className="mcp-permissions">
        {choices.map(scope => (
          <label key={scope}>
            <input className="druks-checkbox" type="checkbox" checked={selected.includes(scope)}
              disabled={!advertised.length || form.busy} onChange={() => toggle(scope)} />
            {scope}
          </label>
        ))}
      </div>}
      {advertised.length > 0 && <p>Save, then sign in again to use the change.</p>}
    </Dialog>
  )
}

export function ClientDialog({ server, save, ...form }: ServerProps) {
  const { title, name, redirectUri } = server
  const [id, setId] = useState(server.clientId ?? '')
  const [secret, setSecret] = useState('')
  const saved = id.trim() === server.clientId ? 'Saved.' : `Saved. Connect ${title} to use the new client.`
  return (
    <Dialog {...form} title={`OAuth client for ${title}`}
      description={redirectUri ? `Make a client at ${title} with this redirect address.` : undefined}
      submit="Save" disabled={!id.trim() || !secret}
      onSubmit={() => save(() => api.setMcpServerClient(name, id.trim(), secret), saved)}>
      {redirectUri
        ? <Field label="Redirect address"><code>{redirectUri}</code></Field>
        : <p>Set urls.endpoint to give the client a redirect address.</p>}
      <Field label="Client ID">
        <TextInput aria-label="Client ID" autoComplete="off" value={id} onChange={event => setId(event.target.value)} />
      </Field>
      <Field label="Client secret">
        <TextInput aria-label="Client secret" type="password" autoComplete="new-password" value={secret} onChange={event => setSecret(event.target.value)} />
      </Field>
      <p><b>A new client ID ends every sign-in of {title}.</b> It is then off until an admin connects it again.</p>
    </Dialog>
  )
}

export function AutomaticClientDialog({ server: { name, title }, save, ...form }: ServerProps) {
  return (
    <Dialog {...form} title="Use the automatic client?" submit="Use automatic" danger
      onSubmit={() => save(() => api.removeMcpServerClient(name), `Druks registers with ${title} by itself again. Connect it to use it.`)}>
      <p>Every sign-in of {title} ends. It is then off until an admin connects it again.</p>
    </Dialog>
  )
}

function useSignIns(name: string, enabled: boolean) {
  return useQuery({
    queryKey: ['mcpServerConnections', name],
    queryFn: () => api.mcpServerConnections(name),
    enabled,
    gcTime: 0,
    retry: false,
  })
}

function SignInCheck({ signIns, children }: { signIns: UseQueryResult<McpServerConnection[]>; children: ReactNode }) {
  if (signIns.isLoading) return <p role="status">Checking sign-ins…</p>
  if (signIns.isError) return <p role="alert">{signIns.error.message} <Button onClick={() => void signIns.refetch()}>Try again</Button></p>
  return children
}

export function DisconnectDialog({ server, save, ...form }: ServerProps) {
  const { name, title, own, key } = server
  const signIns = useSignIns(name, own && server.managesOauth)

  function disconnect() {
    if (key) {
      const removeKey = own ? api.removePersonalMcpServerHeaders : api.removeMcpServerHeaders
      save(() => removeKey(name), `The key of ${title} is deleted.`)
    } else {
      const signOut = own ? api.disconnectPersonalMcpServer : api.disconnectMcpServer
      save(() => signOut(name), `${title} is disconnected.`)
    }
  }

  return (
    <Dialog {...form} title={key ? `Remove the key of ${title}?` : `Disconnect ${title}?`} submit={key ? 'Remove the key' : 'Disconnect'} danger
      disabled={signIns.isLoading || signIns.isError} onSubmit={disconnect}>
      <SignInCheck signIns={signIns}><p>{disconnectEffect(server, signIns.data?.length ?? 0)}</p></SignInCheck>
    </Dialog>
  )
}

export function RemoveDialog({ server, save, ...form }: ServerProps) {
  const { name, title } = server
  const signIns = useSignIns(name, server.managesOauth)
  return (
    <Dialog {...form} title={`Remove ${title}?`} submit={`Remove ${title}`} danger
      disabled={signIns.isLoading || signIns.isError}
      onSubmit={() => save(() => api.removeMcpServer(name), `${title} is removed.`, mcpPath)}>
      <SignInCheck signIns={signIns}>
        <ul>{removalEffects(server, signIns.data?.length ?? 0).map(effect => <li key={effect}>{effect}</li>)}</ul>
      </SignInCheck>
    </Dialog>
  )
}
