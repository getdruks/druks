import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation } from 'wouter'

import { api } from '../api/client'
import type { BrowserProfile, BrowserProfileStatus, NewBrowserProfile } from '../api/types'
import { appLabel } from '../apps/registry'
import { absDay, relTimeFromIso } from '../lib/format'
import { Button, Field, TextInput } from './Control'
import { Switch } from './SettingsPanes'

const STATUS_LABELS: Record<BrowserProfileStatus, string> = {
  needs_login: 'Needs login',
  ready: 'Ready',
  stale: 'Stale',
  anonymous: 'Anonymous — no login needed',
}

const LOGIN_ACTION_LABELS: Record<Exclude<BrowserProfileStatus, 'anonymous'>, string> = {
  needs_login: 'Log in',
  ready: 'Open window',
  stale: 'Reconnect',
}

type Change = (write: () => Promise<unknown>) => Promise<void>

export function BrowserProfilesPane({ isAdmin = false }: { isAdmin?: boolean }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const query = useQuery({
    queryKey: ['browserProfiles'],
    queryFn: () => api.browserProfiles(),
  })
  const [draft, setDraft] = useState<NewBrowserProfile | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function change(write: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await write()
      await queryClient.invalidateQueries({ queryKey: ['browserProfiles'] })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  function createProfile(newProfile: NewBrowserProfile) {
    void change(async () => {
      const profile = await api.createBrowserProfile(newProfile)
      navigate(`/browser-profiles/${encodeURIComponent(profile.id!)}/login`)
    })
  }

  function deleteProfile(profile: BrowserProfile) {
    const question = profile.isShared
      ? `Delete the shared profile for ${profile.site}? Its saved login will be destroyed for everyone.`
      : `Delete your profile for ${profile.site}? Its saved login will be destroyed.`
    if (window.confirm(question)) {
      void change(() => api.deleteBrowserProfile(profile.id!))
    }
  }

  const entries = query.data ?? []
  const ownProfiles = entries.filter((entry) => entry.isOwn)
  const sharedProfiles = entries.filter((entry) => entry.isShared)
  const neededSites = entries.filter((entry) => !entry.id)

  return (
    <div className="set-pane mcp-pane browser-profiles-pane">
      <header className="mcp-pane-head browser-profiles-head">
        <div>
          <h2 className="mcp-pane-title">Browser profiles</h2>
          <p className="mcp-pane-sub">
            Each profile keeps the state of a browser for one site, with a login. A run of an app
            uses your own profile for its site, else the shared profile that an admin keeps.
          </p>
        </div>
        <Button
          variant="primary"
          onClick={() => setDraft({ site: '', isShared: false, isReadOnly: true })}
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
          <div className="browser-profile-switches">
            {isAdmin && (
              <ProfileSwitch
                label="Shared"
                help="People with no profile of their own for this site use this one. You cannot change this later."
                on={draft.isShared}
                onClick={() => setDraft({ ...draft, isShared: !draft.isShared })}
                disabled={busy}
              />
            )}
            <ReadOnlySwitch
              on={draft.isReadOnly}
              onClick={() => setDraft({ ...draft, isReadOnly: !draft.isReadOnly })}
              disabled={busy}
            />
          </div>
          <div className="mcp-actions">
            <Button onClick={() => setDraft(null)} disabled={busy}>
              Cancel
            </Button>
            <Button
              variant="primary"
              onClick={() => createProfile(draft)}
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

      {ownProfiles.length > 0 && (
        <section className="mcp-section">
          <h3 className="mcp-h">
            Your profiles <span className="gl-count">{ownProfiles.length}</span>
          </h3>
          <div className="browser-profile-list">
            {ownProfiles.map((profile) => (
              <ProfileRow
                key={profile.id}
                profile={profile}
                canChange
                busy={busy}
                change={change}
                onDelete={() => deleteProfile(profile)}
              />
            ))}
          </div>
        </section>
      )}

      {sharedProfiles.length > 0 && (
        <section className="mcp-section">
          <h3 className="mcp-h">
            Shared profiles <span className="gl-count">{sharedProfiles.length}</span>
          </h3>
          <div className="browser-profile-list">
            {sharedProfiles.map((profile) => (
              <ProfileRow
                key={profile.id}
                profile={profile}
                canChange={isAdmin}
                busy={busy}
                change={change}
                onDelete={() => deleteProfile(profile)}
              />
            ))}
          </div>
        </section>
      )}

      {neededSites.length > 0 && (
        <section className="mcp-section">
          <h3 className="mcp-h">
            Needed by apps <span className="gl-count">{neededSites.length}</span>
          </h3>
          <div className="browser-profile-list">
            {neededSites.map((entry) => (
              <div className="druks-panel browser-profile-row" key={`${entry.site}:${entry.status}`}>
                <ProfileIdentity entry={entry} />
                <ProfileStatus status={entry.status} />
                {entry.status !== 'anonymous' && (
                  <div className="browser-profile-actions">
                    <Button
                      variant="primary"
                      onClick={() =>
                        createProfile({ site: entry.site, isShared: false, isReadOnly: true })
                      }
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

/** A profile in the list. Its person changes a profile of their own, and an admin a
 * shared one. Everyone else sees a shared profile and the chats that they allowed on it. */
function ProfileRow({
  profile,
  canChange,
  busy,
  change,
  onDelete,
}: {
  profile: BrowserProfile
  canChange: boolean
  busy: boolean
  change: Change
  onDelete: () => void
}) {
  return (
    <div className="druks-panel browser-profile-row">
      <ProfileIdentity entry={profile} />
      <ProfileStatus status={profile.status} />
      {canChange && (
        <div className="browser-profile-switches">
          <ReadOnlySwitch
            on={profile.isReadOnly}
            onClick={() =>
              void change(() => api.updateBrowserProfile(profile.id!, !profile.isReadOnly))
            }
            disabled={busy}
          />
        </div>
      )}
      <AllowedChats profile={profile} busy={busy} change={change} />
      {canChange && (
        <>
          <dl className="browser-profile-times">
            <div>
              <dt>Last refreshed</dt>
              <dd>{relTimeFromIso(profile.lastRefreshedAt)}</dd>
            </div>
            <div>
              <dt>Last used</dt>
              <dd>{relTimeFromIso(profile.lastUsedAt)}</dd>
            </div>
          </dl>
          <div className="browser-profile-actions">
            {profile.status !== 'anonymous' && (
              <a
                className="druks-button druks-button--primary"
                href={`${import.meta.env.BASE_URL}browser-profiles/${encodeURIComponent(profile.id!)}/login`}
              >
                {LOGIN_ACTION_LABELS[profile.status]}
              </a>
            )}
            <button
              className="druks-button druks-button--danger druks-button--quiet"
              onClick={onDelete}
              disabled={busy}
            >
              Delete
            </button>
          </div>
        </>
      )}
    </div>
  )
}

/** The chats whose agent the person allowed on the profile. The card of a chat gives a
 * permission, and this list takes one back. */
function AllowedChats({
  profile,
  busy,
  change,
}: {
  profile: BrowserProfile
  busy: boolean
  change: Change
}) {
  if (!profile.permissions.length) return null
  return (
    <div className="browser-profile-chats">
      <span className="browser-profile-chats-label">Allowed in chats</span>
      <ul aria-label={`Chats allowed on ${profile.site}`}>
        {profile.permissions.map((permission) => (
          <li key={permission.id}>
            <Link href={`/chat/${encodeURIComponent(permission.conversationId)}`}>
              {permission.title ?? 'New conversation'}
            </Link>
            <span>until {absDay(permission.expiresAt)}</span>
            <button
              className="druks-button druks-button--quiet druks-button--compact"
              onClick={() =>
                void change(() => api.removeBrowserPermission(profile.id!, permission.id))
              }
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

function ProfileIdentity({ entry }: { entry: BrowserProfile }) {
  return (
    <div className="browser-profile-identity">
      <span className="browser-profile-name">{entry.site}</span>
      {entry.isShared && <span className="browser-profile-site">Shared</span>}
      {entry.apps.length > 0 && (
        <span className="browser-profile-site">{entry.apps.map(appLabel).join(', ')}</span>
      )}
    </div>
  )
}

function ReadOnlySwitch(props: { on: boolean; onClick: () => void; disabled: boolean }) {
  return (
    <ProfileSwitch
      label="Read only"
      help="Agents and apps can only read pages. Sending a form, posting or submitting is blocked. This applies to everyone who uses this profile."
      {...props}
    />
  )
}

// The help is outside the control, so a click on it does not turn the switch.
function ProfileSwitch({
  label,
  help,
  on,
  onClick,
  disabled,
}: {
  label: string
  help: string
  on: boolean
  onClick: () => void
  disabled: boolean
}) {
  return (
    <div className="browser-profile-switch">
      <Switch on={on} onClick={onClick} disabled={disabled} label={label} />
      <span className="browser-profile-switch-text">
        {label}
        <span className="set-field-help">{help}</span>
      </span>
    </div>
  )
}

function ProfileStatus({ status }: { status: BrowserProfileStatus }) {
  return (
    <span className={`mcp-conn browser-profile-status is-${status.replace('_', '-')}`}>
      <span className="mcp-conn-dot" />
      {STATUS_LABELS[status]}
    </span>
  )
}
