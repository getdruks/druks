import { StrictMode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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

  it.each([
    ['the reply of the browser card', 'message=reply-1', { messageId: 'reply-1' }],
    ['the workflow whose question', 'run=run-1', { runId: 'run-1' }],
  ])('sends %s that opened it with Save', async (_, query, opener) => {
    window.history.pushState({}, '', `/browsers/profiles/profile-1/login?${query}`)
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
    expect(save?.[1]?.body).toBe(JSON.stringify(opener))
    window.history.pushState({}, '', '/')
  })

  it('shows why Druks closed the window, and offers a reload in place of Save and Cancel', async () => {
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
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(reload).toHaveBeenCalledOnce()
  })

  it.each(['save', 'cancel'])('closes the window when Druks no longer keeps it, at %s', async (action) => {
    const gone = 'This sign-in window is no longer open. Reload the page to open a new one.'
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith(`/login-window/${action}`)) {
          return new Response(JSON.stringify({ detail: gone }), { status: 410 })
        }
        return new Response(null, { status: 204 })
      }),
    )
    renderPage()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))
    const [client] = rfbState.instances
    client!.dispatchEvent(new Event('connect'))

    fireEvent.click(screen.getByRole('button', { name: action === 'save' ? 'Save' : 'Cancel' }))

    expect(await screen.findByText(gone)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Reload' })).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
    expect(client!.disconnect).toHaveBeenCalledOnce()
    // The disconnect closes the socket with no reason.
    act(() => {
      client!.socket.dispatchEvent(Object.assign(new Event('close'), { reason: '' }))
    })
    expect(screen.getByText(gone)).toBeTruthy()
  })

  it('keeps the reason of the socket when Druks closes the window during a Save', async () => {
    const gone = 'This sign-in window is no longer open. Reload the page to open a new one.'
    const reason =
      'This sign-in window waited too long, and Druks closed it. Reload the page to open a new one.'
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/login-window/save')) {
          const [client] = rfbState.instances
          client!.socket.dispatchEvent(Object.assign(new Event('close'), { reason }))
          client!.dispatchEvent(new Event('disconnect'))
          return new Response(JSON.stringify({ detail: gone }), { status: 410 })
        }
        return new Response(null, { status: 204 })
      }),
    )
    renderPage()
    await waitFor(() => expect(rfbState.instances).toHaveLength(1))
    const [client] = rfbState.instances
    client!.dispatchEvent(new Event('connect'))

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText(reason)).toBeTruthy()
    await waitFor(() => expect(client!.disconnect).toHaveBeenCalledOnce())
    expect(screen.getByText(reason)).toBeTruthy()
    expect(screen.queryByText(gone)).toBeNull()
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
