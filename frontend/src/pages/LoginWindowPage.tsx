import { useEffect, useRef, useState } from 'react'
import RFB from '@novnc/novnc'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearch } from 'wouter'

import { api } from '../api/client'
import { Page } from '../components/Page'
import { refreshDashboard } from '../lib/dashboard'

type ConnectionState = 'opening' | 'connecting' | 'connected' | 'disconnected' | 'error'

// Druks cannot tell whether the person signed in to the site, so the connected state
// asks for the sign-in: Save stores whatever the browser holds.
function connectionCopy(connection: ConnectionState, site = 'the site'): string {
  return {
    opening: 'Opening browser…',
    connecting: 'Connecting to browser…',
    connected: `Sign in to ${site} in the browser below, then click Save.`,
    disconnected: 'Connection closed',
    error: 'Could not connect',
  }[connection]
}

interface Props {
  id: string
}

export function LoginWindowPage({ id }: Props) {
  const queryClient = useQueryClient()
  const canvas = useRef<HTMLDivElement>(null)
  const rfb = useRef<RFB | null>(null)
  const openingId = useRef(id)
  const opening = useRef<ReturnType<typeof api.openBrowserProfileLoginWindow> | null>(null)
  const [connection, setConnection] = useState<ConnectionState>('opening')
  const [isWindowOpen, setIsWindowOpen] = useState(false)
  const [action, setAction] = useState<'save' | 'cancel' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [closeReason, setCloseReason] = useState('')
  // The reply of a chat or the workflow whose question opened the window.
  const search = new URLSearchParams(useSearch())
  const opener = {
    messageId: search.get('message') ?? undefined,
    runId: search.get('run') ?? undefined,
  }
  const profiles = useQuery({ queryKey: ['browserProfiles'], queryFn: () => api.browserProfiles() })
  const site = profiles.data?.find((profile) => profile.id === id)?.site

  useEffect(() => {
    let isCurrent = true

    async function connect() {
      try {
        if (openingId.current !== id) {
          openingId.current = id
          opening.current = null
        }
        opening.current ??= api.openBrowserProfileLoginWindow(id)
        await opening.current
        if (!isCurrent || !canvas.current) return
        setIsWindowOpen(true)
        setConnection('connecting')
        const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
        const path = `/api/browsers/profiles/${encodeURIComponent(id)}/login-window/ws`
        const socketUrl = `${scheme}://${window.location.host}${path}`
        const socket = new WebSocket(socketUrl)
        // noVNC does not pass on the reason with which Druks closes the socket.
        socket.addEventListener('close', (event) => {
          if (isCurrent) setCloseReason(event.reason)
        })
        const client = new RFB(canvas.current, socket)
        client.scaleViewport = true
        client.resizeSession = false
        client.addEventListener('connect', () => setConnection('connected'))
        client.addEventListener('disconnect', () => {
          if (isCurrent) setConnection('disconnected')
        })
        rfb.current = client
      } catch (caught) {
        if (!isCurrent) return
        setConnection('error')
        setError(caught instanceof Error ? caught.message : String(caught))
      }
    }

    void connect()
    return () => {
      isCurrent = false
      rfb.current?.disconnect()
      rfb.current = null
    }
  }, [id])

  async function save() {
    setAction('save')
    setError(null)
    try {
      await api.saveBrowserProfileLoginWindow(id, opener)
      refreshDashboard(queryClient)
      window.history.back()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
      setAction(null)
    }
  }

  async function cancel() {
    setAction('cancel')
    setError(null)
    try {
      await api.cancelBrowserProfileLoginWindow(id)
      window.history.back()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
      setAction(null)
    }
  }

  const isBusy = action !== null

  return (
    <Page className="page-login-window" scroll="internal">
      <header className="login-window-head">
        <div>
          <span className="login-window-kicker mono">browser profile</span>
          <h1>{site}</h1>
          <p className={`login-window-connection is-${connection}`}>
            {connection === 'disconnected' && closeReason ? closeReason : connectionCopy(connection, site)}
          </p>
          {connection === 'disconnected' && (
            <button type="button" className="druks-button" onClick={() => window.location.reload()}>
              Reload
            </button>
          )}
        </div>
        <div className="login-window-actions">
          <button
            type="button"
            className="druks-button"
            onClick={() => void cancel()}
            disabled={!isWindowOpen || isBusy}
          >
            {action === 'cancel' ? 'Cancelling…' : 'Cancel'}
          </button>
          <button
            type="button"
            className="druks-button druks-button--primary"
            onClick={() => void save()}
            disabled={!isWindowOpen || isBusy}
          >
            {action === 'save' ? 'Saving…' : 'Save'}
          </button>
        </div>
      </header>
      {error && (
        <div className="login-window-error" role="alert">
          {error}
        </div>
      )}
      <div className="login-window-canvas" ref={canvas} aria-label="Remote browser" />
    </Page>
  )
}
