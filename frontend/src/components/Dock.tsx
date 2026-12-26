import { useEffect, useRef, useState, type RefObject } from 'react'
import type { UseQueryResult } from '@tanstack/react-query'
import {
  Activity, ChevronDown, ChevronUp, GripVertical, House, LayoutGrid, MessageSquare,
  Monitor, MonitorCheck, MonitorOff, PencilRuler, Pin, Search, Settings,
} from 'lucide-react'
import { Link, useLocation } from 'wouter'

import type { App, DashboardWaitingCounts, PersonalSettings } from '../api/types'
import { appHome, appLabel } from '../apps/registry'
import { MessageBar } from './MessageBar'
import type { ActionMessage } from '../lib/shell'
import { useTimezone } from '../lib/preferences'
import { useScreenWakeLock } from '../lib/useScreenWakeLock'
import { AppGlyph } from './AppGlyph'
import { Button } from './Control'
import { NotificationBell } from './NotificationBell'
import { Tooltip } from './Tooltip'

interface DockPreferences {
  pinnedApps: App[]
  onChange?: (apps: App[]) => void
}

export function DockPin({ app, pinnedApps, onChange, hasLabel }: DockPreferences & {
  app: App
  hasLabel?: boolean
}) {
  const isPinned = pinnedApps.includes(app)
  const label = isPinned ? 'Pinned to the dock' : 'Keep in dock'
  const isLabelShown = hasLabel && !isPinned
  return (
    <Button
      variant="quiet-icon-toggle"
      size="compact"
      iconOnly={!isLabelShown}
      aria-label={`Keep ${appLabel(app.name)} in the dock`}
      aria-pressed={isPinned}
      title={label}
      aria-disabled={!onChange || undefined}
      onClick={() => {
        if (isPinned) onChange?.(pinnedApps.filter((entry) => entry !== app))
        else onChange?.([...pinnedApps, app])
      }}
    >
      <Pin size={15} fill={isPinned ? 'currentColor' : 'none'} aria-hidden="true" />
      {isLabelShown && <span>{label}</span>}
    </Button>
  )
}

export function WaitingCount({ count }: { count: number | undefined }) {
  if (!count) return null
  return (
    <b className="nv-count">
      <span aria-hidden="true">{count}</span>
      <span className="mcp-sr-only">{`, ${count} waiting on you`}</span>
    </b>
  )
}

export function Dock({
  apps,
  pinnedApps,
  onChange,
  dialog,
  saveError,
  onCloseMessage,
  personal,
  waiting,
  roster,
  openApp,
  isHome,
  isChat,
  isActivity,
  isStudio,
  isSettings,
  chatPath,
  username,
}: DockPreferences & {
  apps: App[]
  dialog: RefObject<HTMLDialogElement | null>
  saveError: ActionMessage | null
  onCloseMessage: () => void
  personal: UseQueryResult<PersonalSettings>
  waiting: DashboardWaitingCounts | undefined
  roster: UseQueryResult<App[]>
  openApp?: App
  isHome: boolean
  isChat: boolean
  isActivity: boolean
  isStudio: boolean
  isSettings: boolean
  chatPath: string
  username: string
}) {
  const [location] = useLocation()
  const timezone = useTimezone()
  const opener = useRef<HTMLButtonElement>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const [search, setSearch] = useState('')
  const [isOpen, setIsOpen] = useState(false)
  const filter = search.trim().toLowerCase()
  const temporaryApp = openApp && !pinnedApps.includes(openApp) ? openApp : undefined
  const tiles = temporaryApp ? [...pinnedApps, temporaryApp] : pinnedApps
  const isLoading = roster.isPending || personal.isPending
  const matches = (app: App) => appLabel(app.name).toLowerCase().includes(filter)
  const visiblePins = pinnedApps.filter(matches)
  const otherApps = apps
    .filter((app) => !pinnedApps.includes(app) && matches(app))
    .sort((left, right) => appLabel(left.name).localeCompare(appLabel(right.name)))

  useEffect(() => {
    if (dialog.current?.open) dialog.current.close()
  }, [dialog, location])

  function movePin(app: App, index: number) {
    const order = pinnedApps.filter((entry) => entry !== app)
    order.splice(index, 0, app)
    onChange?.(order)
  }

  function renderAppRow(app: App) {
    const index = pinnedApps.indexOf(app)
    const isPinned = index >= 0
    // The focus of the keyboard stays on a move button at an end of the list, where a
    // disabled button would lose it.
    const canMoveUp = index > 0
    const canMoveDown = index < pinnedApps.length - 1
    const label = appLabel(app.name)
    return (
      <div
        key={app.name}
        className="nv-row"
        draggable={isPinned && Boolean(onChange)}
        onDragStart={(event) => {
          event.dataTransfer.effectAllowed = 'move'
          event.dataTransfer.setData('text/x-druks-app', app.name)
        }}
        onDragOver={(event) => {
          if (isPinned) event.preventDefault()
        }}
        onDrop={(event) => {
          event.preventDefault()
          const name = event.dataTransfer.getData('text/x-druks-app')
          const source = pinnedApps.find((entry) => entry.name === name)
          if (isPinned && source && source !== app) movePin(source, index)
        }}
      >
        {isPinned && <GripVertical size={14} aria-hidden="true" />}
        <Link href={appHome(app.name)} draggable={false} onClick={() => dialog.current?.close()}>
          <i aria-hidden="true"><AppGlyph name={app.icon} size={16} /></i>
          <span>{label}<small>{app.description}</small></span>
        </Link>
        {isPinned && (
          <div className="nv-move">
            <Button
              variant="quiet" size="compact" iconOnly
              title="Move up"
              aria-label={`Move ${label} up`}
              aria-disabled={!canMoveUp || !onChange || undefined}
              onClick={() => {
                if (canMoveUp) movePin(app, index - 1)
              }}
            >
              <ChevronUp aria-hidden="true" />
            </Button>
            <Button
              variant="quiet" size="compact" iconOnly
              title="Move down"
              aria-label={`Move ${label} down`}
              aria-disabled={!canMoveDown || !onChange || undefined}
              onClick={() => {
                if (canMoveDown) movePin(app, index + 1)
              }}
            >
              <ChevronDown aria-hidden="true" />
            </Button>
          </div>
        )}
        <DockPin app={app} pinnedApps={pinnedApps} onChange={onChange} />
      </div>
    )
  }

  return (
    <>
      <nav className="nv-dock" aria-label="Dock">
        <Link href="/" className="nv-tile" aria-current={isHome ? 'page' : undefined}>
          <i aria-hidden="true"><House size={18} /></i>
          Home
          <WaitingCount count={waiting?.total} />
        </Link>
        <Link href={chatPath} className="nv-tile" aria-current={isChat ? 'page' : undefined}>
          <i aria-hidden="true"><MessageSquare size={17} /></i>
          Chat
        </Link>
        <Link href="/events" className="nv-tile" aria-current={isActivity ? 'page' : undefined}>
          <i aria-hidden="true"><Activity size={18} /></i>
          Activity
        </Link>
        <Link href="/workflows" className="nv-tile" aria-current={isStudio ? 'page' : undefined}>
          <i aria-hidden="true"><PencilRuler size={17} /></i>
          Studio
        </Link>
        <hr className="nv-rule" />
        <div className="nv-apps">
          {!isLoading && tiles.map((app) => (
            <Link
              key={app.name}
              href={appHome(app.name)}
              className={app === temporaryApp ? 'nv-tile nv-temporary' : 'nv-tile'}
              aria-current={openApp?.name === app.name ? 'page' : undefined}
              title={app.description}
            >
              <i aria-hidden="true"><AppGlyph name={app.icon} size={17} /></i>
              <span>{appLabel(app.name)}</span>
              <WaitingCount count={waiting?.byApp[app.name]} />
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
            searchInput.current!.focus()
          }}
        >
          <i aria-hidden="true"><LayoutGrid size={18} /></i>
          All apps
        </button>
        <Link href="/settings/providers" className="nv-tile" aria-current={isSettings ? 'page' : undefined}>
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
          onCloseMessage()
          setSearch('')
          opener.current?.focus()
        }}
        onClick={(event) => {
          if (event.target === event.currentTarget) dialog.current?.close()
        }}
      >
        <div>
          {isOpen && saveError && <MessageBar message={saveError} onClose={onCloseMessage} />}
          <label className="druks-field">
            <Search size={15} aria-hidden="true" />
            <input
              ref={searchInput}
              type="search"
              aria-label="Find an app"
              placeholder="Find an app"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
          {isOpen && isLoading && <p role="status">Loading apps…</p>}
          {isOpen && !isLoading && (
            <div className="nv-results">
              {personal.isError && (
                <div role="alert">
                  Could not load your dock.
                  <Button onClick={() => void personal.refetch()}>Try again</Button>
                </div>
              )}
              {visiblePins.length > 0 && (
                <section aria-label="In your dock">
                  <h2>In your dock · drag to change the order</h2>
                  {visiblePins.map(renderAppRow)}
                </section>
              )}
              {otherApps.length > 0 && (
                <section aria-label="Other apps">
                  <h2>Other apps</h2>
                  <div className="nv-two">{otherApps.map(renderAppRow)}</div>
                </section>
              )}
              {roster.isSuccess && !visiblePins.length && !otherApps.length && (
                <p role="status">{filter ? 'No matching apps.' : 'No apps installed.'}</p>
              )}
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
  let Icon = Monitor
  let title = 'Screen wake lock is inactive while this tab is hidden.'
  if (error) {
    Icon = MonitorOff
    title = `Screen wake lock failed: ${error}`
  } else if (active) {
    Icon = MonitorCheck
    title = 'Keeps the screen awake.'
  }
  return (
    <Tooltip label={title} placement="inline-end">
      <span
        className={active ? 'wake-lock wake-lock-active' : 'wake-lock'}
        aria-label="Screen wake lock status"
        role="img"
        tabIndex={0}
      >
        <Icon size={18} aria-hidden="true" />
      </span>
    </Tooltip>
  )
}
