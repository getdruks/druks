import { StrictMode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { LoginWindowPage } from './LoginWindowPage'

const rfbState = vi.hoisted(() => ({
  instances: [] as Array<EventTarget & { url: string; socket: EventTarget; disconnect: ReturnType<typeof vi.fn> }>,
}))

class FakeWebSocket extends EventTarget {
  url: string

  constructor(url: string) {
    super()
    this.url = url
  }
}

vi.mock('@novnc/novnc', () => {
  class FakeRFB extends EventTarget {
    url: string
    socket: EventTarget & { url: string }
    scaleViewport = false
    resizeSession = true
    disconnect = vi.fn()

    constructor(_target: HTMLElement, socket: EventTarget & { url: string }) {
      super()
      this.url = socket.url
      this.socket = socket
      rfbState.instances.push(this)
    }
  }
  return { default: FakeRFB }
})

function renderPage() {
  vi.stubGlobal('WebSocket', FakeWebSocket)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <LoginWindowPage id="profile-1" />
      </QueryClientProvider>
    </StrictMode>,
  )
}

afterEach(() => {
  cleanup()
  rfbState.instances.length = 0
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('LoginWindowPage', () => {
  it('opens the one-use bridge and saves the browser profile', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async (url) => {
        if (url === '/api/browsers/profiles') {
          return new Response(JSON.stringify([{ id: 'profile-1', site: 'acme.example' }]), {
            status: 200,
          })
        }
        if (url === '/api/browsers/profiles/profile-1/login-window') {
          return new Response(null, { status: 204 })
        }
        if (url === '/api/browsers/profiles/profile-1/login-window/save') {
          return new Response(null, { status: 204 })
        }
        return new Response('{}', { status: 404 })
      },
    )
    vi.stubGlobal('fetch', fetchMock)
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined)

    renderPage()

    expect(await screen.findByRole('heading', { name: 'acme.example' })).toBeTruthy()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/login-window'))).toHaveLength(1)
    expect(rfbState.instances[0]?.url).toBe(
      'ws://localhost:3000/api/browsers/profiles/profile-1/login-window/ws',
    )
    rfbState.instances[0]?.dispatchEvent(new Event('connect'))
    expect(
      await screen.findByText('Sign in to acme.example in the browser below, then click Save.'),
    ).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(back).toHaveBeenCalledOnce())
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          url === '/api/browsers/profiles/profile-1/login-window/save' && init?.method === 'POST',
      ),
    ).toBe(true)
  })

  it('sends the reply of the browser card that opened it with Save', async () => {
    window.history.pushState({}, '', '/browsers/profiles/profile-1/login?message=reply-1')
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async (url) => {
        if (url === '/api/browsers/profiles') {
          return new Response(JSON.stringify([{ id: 'profile-1', site: 'acme.example' }]), {
            status: 200,
          })
        }
        return new Response(null, { status: 204 })
      },
    )
    vi.stubGlobal('fetch', fetchMock)
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined)

    renderPage()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(back).toHaveBeenCalledOnce())
    const save = fetchMock.mock.calls.find(([url]) => url.endsWith('/login-window/save'))
    expect(save?.[1]?.body).toBe(JSON.stringify({ messageId: 'reply-1' }))
    window.history.pushState({}, '', '/')
  })

  it('sends the workflow whose question opened it with Save', async () => {
    window.history.pushState({}, '', '/browsers/profiles/profile-1/login?run=run-1')
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async (url) => {
        if (url === '/api/browsers/profiles') {
          return new Response(JSON.stringify([{ id: 'profile-1', site: 'acme.example' }]), {
            status: 200,
          })
        }
        return new Response(null, { status: 204 })
      },
    )
    vi.stubGlobal('fetch', fetchMock)
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined)

    renderPage()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(back).toHaveBeenCalledOnce())
    const save = fetchMock.mock.calls.find(([url]) => url.endsWith('/login-window/save'))
    expect(save?.[1]?.body).toBe(JSON.stringify({ runId: 'run-1' }))
    window.history.pushState({}, '', '/')
  })

  it('shows why Druks closed the window, and offers a reload', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 204 })))
    const reload = vi.fn()
    vi.spyOn(window, 'location', 'get').mockReturnValue({ ...window.location, reload })
    renderPage()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))
    const [client] = rfbState.instances

    const reason = 'No sign-in window is open for this profile. Reload the page to open a new one.'
    client!.socket.dispatchEvent(Object.assign(new Event('close'), { reason }))
    client!.dispatchEvent(new Event('disconnect'))

    expect(await screen.findByText(reason)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(reload).toHaveBeenCalledOnce()
  })

  it('cancels without writing browser state', async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.endsWith('/login-window')) {
        return new Response(null, { status: 204 })
      }
      if (url.endsWith('/cancel')) return new Response(null, { status: 204 })
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined)
    renderPage()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    await waitFor(() => expect(back).toHaveBeenCalledOnce())
    expect(fetchMock.mock.calls.some(([url]) => url.endsWith('/save'))).toBe(false)
  })
})
