import { useEffect, useRef, useState } from 'react'
import type { UseQueryResult } from '@tanstack/react-query'
import { House, LayoutGrid, MessageSquare, Monitor, MonitorCheck, MonitorOff, Search, Settings } from 'lucide-react'
import { Link, useLocation } from 'wouter'

import type { App } from '../api/types'
import { appHome, appLabel } from '../apps/registry'
import { useTimezone } from '../lib/preferences'
import { useScreenWakeLock } from '../lib/useScreenWakeLock'
import { AppGlyph } from './AppGlyph'
import { Button } from './Control'
import { NotificationBell } from './NotificationBell'
import { Tooltip } from './Tooltip'

export function Dock({
  apps,
  roster,
  openApp,
  isChat,
  chatPath,
  username,
}: {
  apps: App[]
  roster: UseQueryResult<App[]>
  openApp?: App
  isChat: boolean
  chatPath: string
  username: string
}) {
  const [location] = useLocation()
  const timezone = useTimezone()
  const opener = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [search, setSearch] = useState('')
  const [isOpen, setIsOpen] = useState(false)
  const filter = search.trim().toLowerCase()
  const visibleApps = apps.filter(({ name }) => appLabel(name).toLowerCase().includes(filter))

  useEffect(() => {
    if (dialog.current?.open) dialog.current.close()
  }, [location])

  return (
    <>
      <nav className="nv-dock" aria-label="Apps">
        <Link href="/" className="nv-tile" aria-current={!isChat && !openApp ? 'page' : undefined}>
          <i aria-hidden="true"><House size={18} /></i>
          Home
        </Link>
        <Link href={chatPath} className="nv-tile" aria-current={isChat ? 'page' : undefined}>
          <i aria-hidden="true"><MessageSquare size={17} /></i>
          Chat
        </Link>
        <hr className="nv-rule" />
        <div className="nv-apps">
          {apps.map((app) => (
            <Link
              key={app.name}
              href={appHome(app.name)}
              className="nv-tile"
              aria-current={openApp?.name === app.name ? 'page' : undefined}
              title={app.description}
            >
              <i aria-hidden="true"><AppGlyph name={app.icon} size={17} /></i>
              <span>{appLabel(app.name)}</span>
            </Link>
          ))}
        </div>
        <hr className="nv-rule" />
        <button
          ref={opener}
          type="button"
          className="nv-tile"
          aria-haspopup="dialog"
          aria-expanded={isOpen}
          onClick={() => {
            setIsOpen(true)
            dialog.current!.showModal()
            input.current!.focus()
          }}
        >
          <i aria-hidden="true"><LayoutGrid size={18} /></i>
          All apps
        </button>
        <Link href="/settings/providers" className="nv-tile">
          <i aria-hidden="true"><Settings size={17} /></i>
          Settings
        </Link>
        <div className="nv-account">
          <WakeLockIndicator />
          <NotificationBell />
          <Tooltip label={`${username}. Times are shown in ${timezone}.`}>
            <span className="nv-avatar" tabIndex={0} role="img" aria-label={username}>
              {username.charAt(0).toUpperCase()}
            </span>
          </Tooltip>
        </div>
      </nav>
      <dialog
        ref={dialog}
        className="nv-pop"
        aria-label="All apps"
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.preventDefault()
            event.stopPropagation()
            event.currentTarget.close()
          }
        }}
        onClose={(event) => {
          event.stopPropagation()
          setIsOpen(false)
          setSearch('')
          opener.current?.focus()
        }}
        onClick={(event) => {
          if (event.target === event.currentTarget) dialog.current?.close()
        }}
      >
        <div>
          <label className="druks-field">
            <Search size={15} aria-hidden="true" />
            <input
              ref={input}
              type="search"
              aria-label="Find an app"
              placeholder="Find an app"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
          {isOpen && (
            <div className="nv-results">
              {visibleApps.map(({ name, icon, description }) => (
                <Link
                  key={name}
                  href={appHome(name)}
                  className="nv-row"
                  onClick={() => dialog.current?.close()}
                >
                  <i aria-hidden="true"><AppGlyph name={icon} /></i>
                  <span>{appLabel(name)}<small>{description}</small></span>
                </Link>
              ))}
              {roster.isSuccess && !visibleApps.length && (
                <p role="status">{filter ? 'No matching apps.' : 'No apps installed.'}</p>
              )}
              {roster.isPending && <p role="status">Loading apps…</p>}
              {roster.isError && (
                <div role="alert">
                  <p>Could not load installed apps.</p>
                  <Button onClick={() => void roster.refetch()}>Try again</Button>
                </div>
              )}
            </div>
          )}
        </div>
      </dialog>
    </>
  )
}

function WakeLockIndicator() {
  const { active, supported, error } = useScreenWakeLock(true)
  if (!supported) return null
  const title = error
    ? `Screen wake lock failed: ${error}`
    : active
      ? 'Keeps the screen awake.'
      : 'Screen wake lock is inactive while this tab is hidden.'
  return (
    <Tooltip label={title} placement="inline-end">
      <span
        className={`wake-lock${active ? ' wake-lock-active' : ''}`}
        aria-label="Screen wake lock status"
        role="img"
        tabIndex={0}
      >
        {error ? <MonitorOff size={18} aria-hidden="true" /> : active ? <MonitorCheck size={18} aria-hidden="true" /> : <Monitor size={18} aria-hidden="true" />}
      </span>
    </Tooltip>
  )
}
