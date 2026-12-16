import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronRight, CircleHelp, CircleX, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { BrowserProfile, BrowserRecording, NewBrowserProfile } from '../api/types'
import { appLabel } from '../apps/registry'
import { absDay } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { recordingTime, recordingTitle } from '../lib/recordings'
import { Button, Field, TextInput } from './Control'
import { Switch } from './SettingsPanes'

function useCreateProfile() {
  const [, navigate] = useLocation()
  const client = useQueryClient()
  return useMutation({
    mutationFn: api.createBrowserProfile,
    onSuccess: profile => {
      void client.invalidateQueries({ queryKey: ['browserProfiles'] })
      navigate(`/browser-profiles/${encodeURIComponent(profile.id!)}/login`)
    },
  })
}

export function BrowserProfilesPane({ isAdmin, recordings }: { isAdmin: boolean; recordings: BrowserRecording[] }) {
  const timeZone = useTimezone()
  const [, navigate] = useLocation()
  const selected = new URLSearchParams(useSearch()).get('profile')
  const profiles = useQuery({ queryKey: ['browserProfiles'], queryFn: api.browserProfiles })
  const create = useCreateProfile()
  const entries = profiles.data ?? []
  const attention = entries.filter(row => row.status === 'stale' || row.status === 'needs_login')
  const ready = entries.filter(row => row.status === 'ready' || row.status === 'anonymous')
  const profile = selected && entries.find(row => row.id === selected)
  function latest(row: BrowserProfile) {
    return recordings.find(item => item.profileId === row.id && row.id && (!row.lastUsedAt || new Date(item.startedAt) >= new Date(row.lastUsedAt)))
  }

  return (
    <>
      {profiles.isPending && <p role="status">Loading browser profiles…</p>}
      {profiles.isError && <p role="alert">Could not load browser profiles. <Button onClick={() => void profiles.refetch()}>Try again</Button></p>}
      {create.error && <p role="alert">{create.error.message}</p>}
      {profiles.isSuccess && !entries.length && (
        <div className="druks-empty-state agents-empty">
          <h2>No browser profiles</h2>
          <p>Make a profile to save your login to a site.</p>
        </div>
      )}
      {attention.length > 0 && (
        <section className="wf-group" aria-labelledby="attention">
          <header className="wf-group-head"><h2 id="attention">Needs attention <span>{attention.length}</span></h2></header>
          <ul className="wf-attention">
            {attention.map(row => {
              const isStale = row.status === 'stale'
              const look = isStale ? 'failed' : 'waits'
              const Icon = isStale ? CircleX : CircleHelp
              const last = latest(row)
              return (
                <li key={row.id ?? row.site}>
                  <span className={`wf-mark wf-mark--${look}`} aria-hidden="true"><Icon size={18} /></span>
                  <div>
                    {row.id
                      ? <Link className="br-name" href={profilePath(row.id)}><strong>{row.site}</strong></Link>
                      : <strong>{row.site}</strong>}
                    <p className={`wf-what wf-what--${look}`}>
                      <b>{isStale ? 'Signed out' : 'Waits for your login'}</b>
                      {row.isShared && ' · Shared with everyone'}
                      {isStale && last?.conversationId && <> · Last chat “{recordingTitle(last)}”</>}
                      {row.apps.length > 0 && <> · {row.apps.map(appLabel).join(', ')} {row.apps.length === 1 ? 'uses' : 'use'} this site.</>}
                    </p>
                  </div>
                  {!row.id ? (
                    <Button size="compact" disabled={create.isPending} onClick={() => create.mutate({ site: row.site, isShared: false, isReadOnly: true })}>Log in</Button>
                  ) : (row.isOwn || isAdmin) && (
                    <a className="druks-button druks-button--compact" href={loginPath(row.id)}>Log in</a>
                  )}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {ready.length > 0 && (
        <section className="wf-group" aria-labelledby="ready">
          <header className="wf-group-head"><h2 id="ready">Ready <span>{ready.length}</span></h2></header>
          <ul className="br-sites">
            {ready.map(row => {
              const agent = latest(row)?.agent
              const used = row.lastUsedAt && `Used${agent ? ' by ' + agent : ''} ${recordingTime(row.lastUsedAt, timeZone).replace(/^Today|^Yesterday/, day => day.toLowerCase())}`
              const access = row.isShared ? 'Shared with everyone' : row.isReadOnly ? 'Agents can only read' : 'Agents can make changes'
              const content = <>
                <span className="br-letter" aria-hidden="true">{row.site.split('.').at(-2)?.[0]}</span>
                <span className="br-words">
                  <strong>{row.site}</strong>
                  <span className="wf-sub">{[used, row.id ? access : 'Needs no login', row.apps.map(appLabel).join(', ')].filter(Boolean).join(' · ')}</span>
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </>
              return (
                <li key={row.id ?? row.site}>
                  {row.id
                    ? <Link className="br-site" href={profilePath(row.id)}>{content}</Link>
                    : <Link className="br-site" href={sitePath(row.site)}>{content}</Link>}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {profile && <ProfileDialog profile={profile} agent={latest(profile)?.agent} canChange={profile.isOwn || isAdmin} onClose={() => navigate('/browsers', { replace: true })} />}
    </>
  )
}

const profilePath = (id: string) => `/browsers?profile=${encodeURIComponent(id)}`
const loginPath = (id: string) => `${import.meta.env.BASE_URL}browser-profiles/${encodeURIComponent(id)}/login`
const sitePath = (site: string) => `/browsers/recordings?site=${encodeURIComponent(site)}`

function ProfileWindow({ title, description, children, actions, onClose }: {
  title: string; description?: string; children: ReactNode; actions: ReactNode; onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  return (
    <dialog ref={dialog} className="druks-dialog agents-dialog agents-dialog--small br-window" aria-labelledby="site" onClose={onClose}>
      <header className="agents-dialog-head">
        <div><h2 id="site">{title}</h2>{description && <p>{description}</p>}</div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="agents-dialog-body">{children}</div>
      {actions && <footer className="agents-dialog-foot">{actions}</footer>}
    </dialog>
  )
}

function ReadOnlySwitch(props: { on: boolean; onClick: () => void; disabled: boolean }) {
  return (
    <div className="br-switch">
      <span><strong>Read only</strong><span>Agents and apps can only read pages. The browser blocks forms and posts.</span></span>
      <Switch {...props} label="Read only" />
    </div>
  )
}

export function NewProfileDialog({ isAdmin, onClose }: { isAdmin: boolean; onClose: () => void }) {
  const [draft, setDraft] = useState<NewBrowserProfile>({ site: '', isShared: false, isReadOnly: true })
  const create = useCreateProfile()
  return (
    <ProfileWindow title="New profile" onClose={onClose} actions={<>
      <Button size="compact" variant="quiet" onClick={onClose} disabled={create.isPending}>Cancel</Button>
      <Button size="compact" variant="primary" onClick={() => create.mutate(draft)} disabled={create.isPending || !draft.site.trim()}>Create and log in</Button>
    </>}>
      <Field label="Site">
        <TextInput aria-label="Site" placeholder="atlas.example" value={draft.site} onChange={event => setDraft({ ...draft, site: event.target.value })} disabled={create.isPending} />
      </Field>
      {isAdmin && <div className="br-switch">
        <span><strong>Shared</strong><span>People with no profile of their own for this site use this one. You cannot change this later.</span></span>
        <Switch label="Shared" on={draft.isShared} onClick={() => setDraft({ ...draft, isShared: !draft.isShared })} disabled={create.isPending} />
      </div>}
      <ReadOnlySwitch on={draft.isReadOnly} onClick={() => setDraft({ ...draft, isReadOnly: !draft.isReadOnly })} disabled={create.isPending} />
      {create.error && <p role="alert">{create.error.message}</p>}
    </ProfileWindow>
  )
}

function ProfileDialog({ profile, agent, canChange, onClose }: {
  profile: BrowserProfile; agent?: string | null; canChange: boolean; onClose: () => void
}) {
  const timeZone = useTimezone()
  const client = useQueryClient()
  const change = useMutation({
    mutationFn: (write: () => Promise<unknown>) => write(),
    onSuccess: () => client.invalidateQueries({ queryKey: ['browserProfiles'] }),
  })
  const id = profile.id!
  function remove() {
    const question = profile.isShared
      ? `Delete the shared profile for ${profile.site}? Druks will delete the saved login for everyone.`
      : `Delete your profile for ${profile.site}? Druks will delete your saved login.`
    if (window.confirm(question)) change.mutate(() => api.deleteBrowserProfile(id), { onSuccess: onClose })
  }
  return (
    <ProfileWindow title={profile.site} description={profile.isShared ? 'Shared with everyone' : 'Your profile'} onClose={onClose} actions={canChange && <>
      <Button size="compact" variant="quiet" onClick={remove} disabled={change.isPending}>Delete</Button>
      <a className="druks-button druks-button--primary druks-button--compact" href={loginPath(id)}>{profile.status === 'needs_login' ? 'Log in' : 'Log in again'}</a>
    </>}>
      {canChange && <ReadOnlySwitch on={profile.isReadOnly} onClick={() => change.mutate(() => api.updateBrowserProfile(id, !profile.isReadOnly))} disabled={change.isPending} />}
      <dl>
        {!canChange && <div><dt>Read only</dt><dd>{profile.isReadOnly ? 'On' : 'Off'}</dd></div>}
        <div><dt>Last used</dt><dd>
          {profile.lastUsedAt ? recordingTime(profile.lastUsedAt, timeZone) : 'Never'}{profile.lastUsedAt && agent && ` by ${agent}`}
          <br /><Link href={sitePath(profile.site)}>See what agents did here</Link>
        </dd></div>
        {profile.lastRefreshedAt && <div><dt>Last login</dt><dd>{recordingTime(profile.lastRefreshedAt, timeZone)}</dd></div>}
        {profile.apps.length > 0 && <div><dt>Apps</dt><dd>{profile.apps.map(appLabel).join(', ')}</dd></div>}
        {profile.permissions.length > 0 && <div><dt>Allowed in</dt><dd>
          <ul aria-label={`Chats allowed on ${profile.site}`}>
            {profile.permissions.map(permission => (
              <li key={permission.id}>
                <span>
                  <Link href={`/chat/${encodeURIComponent(permission.conversationId)}`}>{permission.title ?? 'New conversation'}</Link>
                  <br /><small>until {absDay(permission.expiresAt, timeZone)}</small>
                </span>
                <button type="button" disabled={change.isPending} onClick={() => change.mutate(() => api.removeBrowserPermission(id, permission.id))}>Remove</button>
              </li>
            ))}
          </ul>
        </dd></div>}
      </dl>
      {change.error && <p role="alert">{change.error.message}</p>}
    </ProfileWindow>
  )
}
