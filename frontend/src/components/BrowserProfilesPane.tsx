import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { BrowserSession, BrowserSessionStatus, BrowserSessionSwitches } from '../api/types'
import { appLabel } from '../apps/registry'
import { relTimeFromIso } from '../lib/format'
import { Button, Field, TextInput } from './Control'
import { Switch } from './SettingsPanes'

const STATUS_LABELS: Record<BrowserSessionStatus, string> = {
  needs_login: 'Needs login',
  ready: 'Ready',
  stale: 'Stale',
  anonymous: 'Anonymous — no login needed',
}

const LOGIN_ACTION_LABELS: Record<Exclude<BrowserSessionStatus, 'anonymous'>, string> = {
  needs_login: 'Log in',
  ready: 'Open window',
  stale: 'Reconnect',
}

const FIRST_SWITCHES: BrowserSessionSwitches = { isShared: false, isReadOnly: true }

// The name that the chat shows for the Bot of a conversation with no saved agent.
const BOT_NAME = 'Druks'

type Change = (write: () => Promise<unknown>) => Promise<void>

export function BrowserProfilesPane() {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  // An agent's link in a chat names the site and the agent that asks for its login.
  const params = new URLSearchParams(useSearch())
  const requestSite = params.get('site')
  const query = useQuery({
    queryKey: ['browserSessions'],
    queryFn: () => api.browserSessions(),
  })
  const [draft, setDraft] = useState<({ site: string } & BrowserSessionSwitches) | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function change(write: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await write()
      await queryClient.invalidateQueries({ queryKey: ['browserSessions'] })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  function signIn(site: string, switches: BrowserSessionSwitches) {
    void change(async () => {
      const profile = await api.createBrowserSession(site, switches)
      navigate(`/browser-sessions/${encodeURIComponent(profile.id!)}/login`)
    })
  }

  function deleteProfile(profile: BrowserSession) {
    if (window.confirm(`Delete your profile for ${profile.site}? Its saved login will be destroyed.`)) {
      void change(() => api.deleteBrowserSession(profile.id!))
    }
  }

  const entries = query.data ?? []
  const own = entries.filter((entry) => entry.isOwn)
  const shared = entries.filter((entry) => entry.id && !entry.isOwn)
  const needed = entries.filter((entry) => !entry.id)

  return (
    <div className="set-pane mcp-pane browser-sessions-pane">
      <header className="mcp-pane-head browser-sessions-head">
        <div>
          <h2 className="mcp-pane-title">Browser profiles</h2>
          <p className="mcp-pane-sub">
            Your saved logins to sites. A run of an app uses your own profile for its site, else
            the profile someone shares with everyone.
          </p>
        </div>
        <Button
          variant="primary"
          onClick={() => setDraft({ site: '', ...FIRST_SWITCHES })}
          disabled={busy || Boolean(draft)}
        >
          New profile
        </Button>
      </header>

      {query.isPending && <p role="status">Loading browser profiles…</p>}
      {query.isError && (
        <p className="mcp-error" role="alert">
          Could not load browser profiles.{' '}
          <Button onClick={() => void query.refetch()}>Try again</Button>
        </p>
      )}
      {error && (
        <div className="mcp-error" role="alert">
          {error}
        </div>
      )}

      {requestSite && (
        <AccessRequest
          site={requestSite}
          agentId={params.get('agent')}
          busy={busy}
          change={change}
        />
      )}

      {draft && (
        <section className="druks-panel mcp-custom-body" aria-label="New profile">
          <Field label="Site">
            <TextInput
              aria-label="Site"
              placeholder="atlas.example"
              value={draft.site}
              onChange={(event) => setDraft({ ...draft, site: event.target.value })}
              disabled={busy}
            />
          </Field>
          <ProfileSwitches
            switches={draft}
            onChange={(switches) => setDraft({ ...draft, ...switches })}
            disabled={busy}
          />
          <div className="mcp-actions">
            <Button onClick={() => setDraft(null)} disabled={busy}>
              Cancel
            </Button>
            <Button
              variant="primary"
              onClick={() => signIn(draft.site, draft)}
              disabled={busy || !draft.site.trim()}
            >
              Create and log in
            </Button>
          </div>
        </section>
      )}

      {query.isSuccess && entries.length === 0 && !draft && (
        <div className="druks-empty-state">
          <h3>No browser profiles</h3>
          <p>Make a profile to save your login to a site.</p>
        </div>
      )}

      {own.length > 0 && (
        <section className="mcp-section">
          <h3 className="mcp-h">
            Your profiles <span className="gl-count">{own.length}</span>
          </h3>
          <div className="browser-session-list">
            {own.map((profile) => (
              <div className="druks-panel browser-session-row" key={profile.id}>
                <ProfileIdentity entry={profile} />
                <SessionStatus status={profile.status} />
                <ProfileSwitches
                  switches={profile}
                  onChange={(switches) =>
                    void change(() => api.updateBrowserSession(profile.id!, switches))
                  }
                  disabled={busy}
                />
                <AllowedAgents profile={profile} busy={busy} change={change} />
                <dl className="browser-session-times">
                  <div>
                    <dt>Last refreshed</dt>
                    <dd>{relTimeFromIso(profile.lastRefreshedAt)}</dd>
                  </div>
                  <div>
                    <dt>Last used</dt>
                    <dd>{relTimeFromIso(profile.lastUsedAt)}</dd>
                  </div>
                </dl>
                <div className="browser-session-actions">
                  {profile.status !== 'anonymous' && (
                    <a
                      className="druks-button druks-button--primary"
                      href={`${import.meta.env.BASE_URL}browser-sessions/${encodeURIComponent(profile.id!)}/login`}
                    >
                      {LOGIN_ACTION_LABELS[profile.status]}
                    </a>
                  )}
                  <button
                    className="druks-button druks-button--danger druks-button--quiet"
                    onClick={() => deleteProfile(profile)}
                    disabled={busy}
                  >
                    Delete
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {shared.length > 0 && (
        <section className="mcp-section">
          <h3 className="mcp-h">
            Shared by others <span className="gl-count">{shared.length}</span>
          </h3>
          <div className="browser-session-list">
            {shared.map((profile) => (
              <div className="druks-panel browser-session-row" key={profile.id}>
                <ProfileIdentity entry={profile} />
                <SessionStatus status={profile.status} />
                <AllowedAgents profile={profile} busy={busy} change={change} />
              </div>
            ))}
          </div>
        </section>
      )}

      {needed.length > 0 && (
        <section className="mcp-section">
          <h3 className="mcp-h">
            Needed by apps <span className="gl-count">{needed.length}</span>
          </h3>
          <div className="browser-session-list">
            {needed.map((entry) => (
              <div className="druks-panel browser-session-row" key={`${entry.site}:${entry.status}`}>
                <ProfileIdentity entry={entry} />
                <SessionStatus status={entry.status} />
                {entry.status !== 'anonymous' && (
                  <div className="browser-session-actions">
                    <Button
                      variant="primary"
                      onClick={() => signIn(entry.site, FIRST_SWITCHES)}
                      disabled={busy}
                    >
                      Log in
                    </Button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}

/** The request of an agent's link: the button follows the profile that serves the
 * site for the person. */
function AccessRequest({
  site,
  agentId,
  busy,
  change,
}: {
  site: string
  agentId: string | null
  busy: boolean
  change: Change
}) {
  const [, navigate] = useLocation()
  const [isDone, setDone] = useState(false)
  const agent = useQuery({
    queryKey: ['agent', agentId],
    queryFn: () => api.agent(agentId!),
    enabled: Boolean(agentId),
  })
  const lookup = useQuery({
    queryKey: ['browserSessions', 'lookup', site],
    queryFn: () => api.lookupBrowserSession(site),
  })

  if (agent.isError) {
    return (
      <div className="mcp-error" role="alert">
        This link names an agent that you cannot use.
      </div>
    )
  }
  const name = agentId ? agent.data?.name : BOT_NAME
  if (!name || !lookup.isSuccess) return <p role="status">Loading the request…</p>
  const profile = lookup.data

  function allow() {
    void change(async () => {
      await api.allowBrowserAgent(profile!.id!, agentId)
      setDone(true)
    })
  }

  function signIn() {
    void change(async () => {
      const own = profile?.isOwn ? profile : await api.createBrowserSession(site, FIRST_SWITCHES)
      await api.allowBrowserAgent(own.id!, agentId)
      navigate(`/browser-sessions/${encodeURIComponent(own.id!)}/login`)
    })
  }

  let action
  if (isDone) {
    action = <p role="status">Allowed. Ask again in the chat.</p>
  } else if (
    profile?.status === 'ready' &&
    profile.agents.some((permission) => permission.agentId === agentId)
  ) {
    action = <p>{name} can use this login already.</p>
  } else if (profile?.status === 'ready') {
    action = (
      <Button variant="primary" onClick={allow} disabled={busy}>
        Allow
      </Button>
    )
  } else {
    action = (
      <Button variant="primary" onClick={signIn} disabled={busy}>
        Sign in
      </Button>
    )
  }
  return (
    <section className="druks-panel browser-session-request" aria-label="Login request">
      <p>
        <strong>{name}</strong> wants to use your login for <strong>{site}</strong>.
      </p>
      <div className="browser-session-actions">{action}</div>
    </section>
  )
}

function AllowedAgents({
  profile,
  busy,
  change,
}: {
  profile: BrowserSession
  busy: boolean
  change: Change
}) {
  if (!profile.agents.length) return null
  return (
    <div className="browser-session-agents">
      <span className="browser-session-agents-label">Allowed agents</span>
      <ul aria-label={`Agents allowed on ${profile.site}`}>
        {profile.agents.map((permission) => (
          <li key={permission.id}>
            {permission.agentName ?? BOT_NAME}
            <button
              className="druks-button druks-button--quiet druks-button--compact"
              onClick={() => void change(() => api.removeBrowserAgent(profile.id!, permission.id))}
              disabled={busy}
            >
              Remove
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function ProfileIdentity({ entry }: { entry: BrowserSession }) {
  return (
    <div className="browser-session-identity">
      <span className="browser-session-name">{entry.site}</span>
      {entry.id && !entry.isOwn && (
        <span className="browser-session-site">Shared by {entry.owner}</span>
      )}
      {entry.apps.length > 0 && (
        <span className="browser-session-site">{entry.apps.map(appLabel).join(', ')}</span>
      )}
    </div>
  )
}

function ProfileSwitches({
  switches,
  onChange,
  disabled,
}: {
  switches: BrowserSessionSwitches
  onChange: (switches: BrowserSessionSwitches) => void
  disabled: boolean
}) {
  const { isShared, isReadOnly } = switches
  return (
    <div className="browser-session-switches">
      <label className="browser-session-switch">
        <Switch
          on={isShared}
          onClick={() => onChange({ isShared: !isShared, isReadOnly })}
          disabled={disabled}
          label="Everyone"
        />
        <span className="browser-session-switch-text">
          Everyone
          <span className="set-field-help">
            People with no profile of their own for this site use yours.
          </span>
        </span>
      </label>
      <label className="browser-session-switch">
        <Switch
          on={isReadOnly}
          onClick={() => onChange({ isShared, isReadOnly: !isReadOnly })}
          disabled={disabled}
          label="Read only"
        />
        <span className="browser-session-switch-text">
          Read only
          <span className="set-field-help">
            Agents and apps can only read pages. Sending a form, posting or submitting is
            blocked. This applies to everyone who uses this login.
          </span>
        </span>
      </label>
    </div>
  )
}

function SessionStatus({ status }: { status: BrowserSessionStatus }) {
  return (
    <span className={`mcp-conn browser-session-status is-${status.replace('_', '-')}`}>
      <span className="mcp-conn-dot" />
      {STATUS_LABELS[status]}
    </span>
  )
}
