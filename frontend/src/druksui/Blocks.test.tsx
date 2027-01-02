import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api } from '../api/client'
import type { Action, Block, CardBlock, EmptyStateBlock, Operation, PageEntry } from '../api/types'
import { ActionMessageProvider } from '../components/MessageBar'
import { Blocks } from './Blocks'
import { PagesContext } from './pages'

vi.mock('../api/client', async () => {
  const real = await vi.importActual<typeof import('../api/client')>('../api/client')
  return {
    ApiError: real.ApiError,
    api: { callOperation: vi.fn(), readPage: vi.fn(), upload: vi.fn(), listApps: vi.fn() },
  }
})

const callOperation = vi.mocked(api.callOperation)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})
beforeEach(() => {
  callOperation.mockResolvedValue(undefined)
})

const PAGES: PageEntry[] = [
  {
    name: 'notes',
    label: 'notes',
    path: '/field_notes',
    parent: '',
    subjectType: '',
    order: 0,
  },
  {
    name: 'note',
    label: 'note',
    path: '/field_notes/notes/{note_id}',
    parent: '',
    subjectType: '',
    order: 1,
  },
]

const OPERATIONS: Operation[] = [
  { id: 'set_status', method: 'POST', path: '/api/apps/software_factory/tickets/{identifier}/status' },
]

// ``path`` is set for a page that a chat message shows.
function renderBlocks(blocks: Block[], path?: string) {
  const location = memoryLocation({ path: '/field_notes', record: true })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const rendered = render(
    <QueryClientProvider client={queryClient}>
      <Router hook={location.hook} searchHook={location.searchHook}>
        <PagesContext.Provider
          value={{ app: 'field_notes', pages: PAGES, operations: OPERATIONS, path }}
        >
          <ActionMessageProvider><Blocks blocks={blocks} /></ActionMessageProvider>
        </PagesContext.Provider>
      </Router>
    </QueryClientProvider>,
  )
  return { ...rendered, location }
}

describe('the display core', () => {
  it('renders text, markdown, a callout, and a divider', () => {
    const { container } = renderBlocks([
      { block: 'text', text: 'a jotted observation' },
      { block: 'markdown', text: '**bold gist**' },
      {
        block: 'callout',
        tone: 'warning',
        title: 'Stale',
        text: 'No answer for 2 days.',
        controls: [],
      },
      { block: 'divider' },
    ])

    expect(screen.getByText('a jotted observation')).toBeTruthy()
    expect(screen.getByText('bold gist').tagName).toBe('STRONG')
    expect(screen.getByText('Stale')).toBeTruthy()
    expect(container.querySelector('.dui-callout-warning')).toBeTruthy()
    expect(container.querySelector('hr.dui-divider')).toBeTruthy()
  })

  it('quotes words it did not write, as they arrived', () => {
    const { container } = renderBlocks([{ block: 'quote', text: 'one\ntwo' }])

    const quoted = container.querySelector('blockquote.dui-quote')
    expect(quoted?.textContent).toBe('one\ntwo')
  })

  it('nests blocks through sections and cards', () => {
    const { container } = renderBlocks([
      {
        block: 'section',
        title: 'Recent',
        name: 'recent',
        controls: [],
        follows: null,
        blocks: [
          {
            block: 'card',
            title: 'Note 7',
            description: 'its gist',
            blocks: [{ block: 'text', text: 'the body' }],
            controls: [],
          },
        ],
      },
    ])

    expect(container.querySelector('[data-region="recent"]')).toBeTruthy()
    expect(screen.getByText('Recent')).toBeTruthy()
    expect(screen.getByText('Note 7')).toBeTruthy()
    expect(screen.getByText('the body')).toBeTruthy()
  })

  it('renders an empty state with its actions', () => {
    renderBlocks([
      {
        block: 'empty_state',
        title: 'No notes yet',
        description: 'Write one.',
        controls: [{ block: 'link', label: 'Write a note', page: 'notes', arguments: {}, url: '', subject: null }],
      },
    ])

    expect(screen.getByText('No notes yet')).toBeTruthy()
    expect(screen.getByText('Write a note').getAttribute('href')).toBe('/field_notes')
    expect(screen.getByText('Write a note').className).toContain('dui-action')
  })
  it('renders a callout with its next-step control', () => {
    renderBlocks([
      {
        block: 'callout',
        tone: 'info',
        title: 'Connect the Gmail app first',
        text: 'Paste the Gmail OAuth client.',
        controls: [
          {
            block: 'link',
            label: 'Settings → Connections',
            page: '',
            arguments: {},
            url: '/settings/connections',
            subject: null,
          },
        ],
      },
    ])

    expect(screen.getByText('Connect the Gmail app first')).toBeTruthy()
    const services = screen.getByRole('link', { name: 'Settings → Connections' })
    expect(services.getAttribute('href')).toBe('/settings/connections')
    expect(services.getAttribute('target')).toBeNull()
    expect(services.getAttribute('aria-label')).toBeNull()
  })
})

describe('links', () => {
  it('fills a page path from its arguments', () => {
    renderBlocks([
      { block: 'link', label: 'Open', page: 'note', arguments: { note_id: '7' }, url: '', subject: null },
    ])

    expect(screen.getByText('Open').getAttribute('href')).toBe('/field_notes/notes/7')
  })

  it('opens an external url in a new tab', () => {
    renderBlocks([
      { block: 'link', label: 'Status', page: '', arguments: {}, url: 'https://example.com', subject: null },
    ])

    const link = screen.getByRole('link', { name: 'Status (opens in a new tab)' })
    expect(link.getAttribute('href')).toBe('https://example.com')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('title')).toBe('Opens in a new tab')
    expect(link.className).toContain('dui-link')
    expect(link.className).not.toContain('dui-action')
  })

  it('leaves an /api/ url to the browser in this tab', () => {
    renderBlocks([
      { block: 'link', label: 'Connect', page: '', arguments: {}, url: '/api/oauth/acme/connect', subject: null },
    ])

    const link = screen.getByRole('link', { name: 'Connect' })
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    link.dispatchEvent(click)
    expect(click.defaultPrevented).toBe(false)
    expect(link.getAttribute('target')).toBeNull()
  })

  it('opens an /api/ url in a new tab from a page that a message shows', () => {
    renderBlocks(
      [{ block: 'link', label: 'Connect', page: '', arguments: {}, url: '/api/oauth/acme/connect', subject: null }],
      '/notes/7',
    )

    const link = screen.getByRole('link', { name: 'Connect (opens in a new tab)' })
    expect(link.getAttribute('href')).toBe('/api/oauth/acme/connect')
    expect(link.getAttribute('target')).toBe('_blank')
  })

  it('opens a file in a new tab', () => {
    const sweep = { id: 'a', name: 'sweep.csv', contentType: 'text/csv', size: 12, url: '/api/files/a' }
    renderBlocks([{ block: 'files', title: '', files: [sweep] }])

    const link = screen.getByRole('link', { name: 'sweep.csv (opens in a new tab)' })
    expect(link.getAttribute('href')).toBe('/api/files/a')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toBe('noreferrer')
    expect(link.querySelector('.dui-link-external')).not.toBeNull()
  })

  it('shows a link to an undeclared page as broken', () => {
    const { container } = renderBlocks([
      { block: 'link', label: 'Ghost', page: 'nowhere', arguments: {}, url: '', subject: null },
    ])

    expect(container.querySelector('.dui-link-broken')).toBeTruthy()
    expect(screen.getByText('Ghost').tagName).toBe('SPAN')
  })

  it('shows a link missing an argument as broken', () => {
    const { container } = renderBlocks([
      { block: 'link', label: 'Open', page: 'note', arguments: {}, url: '', subject: null },
    ])

    expect(container.querySelector('.dui-link-broken')).toBeTruthy()
  })
})

describe('an unknown block', () => {
  it('names the block and keeps the rest of the page', () => {
    renderBlocks([
      { block: 'hologram' } as unknown as Block,
      { block: 'text', text: 'still here' },
    ])

    expect(screen.getByRole('alert').textContent).toContain('hologram')
    expect(screen.getByText('still here')).toBeTruthy()
  })
})

describe('a subject link', () => {
  it('routes to the subject page inside the dashboard', () => {
    renderBlocks([
      {
        block: 'link',
        label: 'Everything druks did',
        page: '',
        arguments: {},
        url: '',
        subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
      },
    ])

    const link = screen.getByText('Everything druks did')
    expect(link.getAttribute('href')).toBe('/field_notes/note/7')
    expect(link.getAttribute('target')).toBeNull()
  })
})

describe('Cards', () => {
  function card(title: string): CardBlock {
    return { block: 'card', title, description: '', blocks: [], controls: [] }
  }
  const nothingYet: EmptyStateBlock = {
    block: 'empty_state',
    title: 'No peer yet',
    description: 'Add one and it shows here.',
    controls: [],
  }

  function ticketCard(title: string, identifier: string): CardBlock {
    return {
      block: 'card',
      title,
      description: identifier,
      blocks: [],
      controls: [],
      drag: { identifier },
      link: {
        block: 'link',
        label: title,
        page: 'note',
        arguments: { note_id: '7' },
        url: '',
        subject: null,
      },
    }
  }

  function moveAction(status: string): Action {
    return {
      block: 'action',
      label: `Move to ${status}`,
      operation: 'set_status',
      arguments: { status },
      fields: [],
      tone: 'default',
      confirm: '',
      refresh: 'none',
      link: null,
    }
  }

  function transfer() {
    const data: Record<string, string> = {}
    return {
      setData(type: string, value: string) {
        data[type] = value
      },
      getData(type: string) {
        return data[type] ?? ''
      },
      effectAllowed: 'move',
      dropEffect: 'move',
    }
  }

  describe('Markdown in a card', () => {
    const profile: CardBlock = {
      ...card('Profile'),
      blocks: [{ block: 'markdown', text: '**First paragraph**\n\nLast paragraph' }],
    }
    let height: number
    let resize: () => void

    beforeEach(() => {
      height = 300
      vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
        if (this.tagName === 'A') {
          const top = this.textContent === 'First' ? 220 : 420
          return new DOMRect(0, top, 60, 20)
        }
        return new DOMRect(0, 200, 500, height)
      })
      vi.stubGlobal('ResizeObserver', class {
        constructor(measure: () => void) { resize = measure }
        observe() {}
        disconnect() {}
      })
    })

    afterEach(() => {
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    })

    it('folds only the Markdown that fills a card, and Show more keeps it open when the page reads itself again', () => {
      const blocks: Block[] = [
        profile,
        { block: 'markdown', text: 'Outside' },
        { ...card('Notes'), blocks: [{ block: 'markdown', text: 'Inside' }, { block: 'divider' }] },
      ]
      const { rerender } = render(<Blocks blocks={blocks} />)
      const more = screen.getByRole('button', { name: 'Show more' })
      const text = document.getElementById(more.getAttribute('aria-controls')!)!
      expect(text.contains(screen.getByText('First paragraph'))).toBe(true)
      expect(text.style.maxHeight).toBe('158.5px')
      expect(text.style.overflow).toBe('clip')

      fireEvent.click(more)
      rerender(<Blocks blocks={blocks} />)

      expect(text.style.maxHeight).toBe('')
      expect(text.contains(screen.getByText('Last paragraph'))).toBe(true)
      expect(screen.queryByRole('button')).toBeNull()
    })

    it('offers Show more only while the text exceeds the fold height', () => {
      height = 159
      renderBlocks([profile])
      const more = screen.getByRole('button', { name: 'Show more' })
      const text = document.getElementById(more.getAttribute('aria-controls')!)!

      height = 158.5
      act(() => resize())
      expect(screen.queryByRole('button')).toBeNull()
      expect(text.style.maxHeight).toBe('')

      height = 200
      act(() => resize())
      expect(screen.getByRole('button', { name: 'Show more' })).toBeTruthy()
    })

    it('keeps links below the fold out of keyboard focus until Show more opens the text', () => {
      renderBlocks([{
        ...profile,
        blocks: [{ block: 'markdown', text: '[First](/first)\n\n[Last](/last)' }],
      }])
      expect(screen.getByRole('link', { name: 'First' }).hasAttribute('inert')).toBe(false)
      expect(screen.getByRole('link', { name: 'Last' }).hasAttribute('inert')).toBe(true)
      const more = screen.getByRole('button', { name: 'Show more', expanded: false })
      expect(more.tagName).toBe('BUTTON')
      expect(more.tabIndex).toBe(0)
      more.focus()
      expect(document.activeElement).toBe(more)

      // jsdom does not send the native click for Enter.
      expect(fireEvent.keyDown(more, { key: 'Enter' })).toBe(true)
      fireEvent.click(more, { detail: 0 })

      expect(document.activeElement?.id).toBe(more.getAttribute('aria-controls'))
      const last = screen.getByRole('link', { name: 'Last' })
      expect(last.hasAttribute('inert')).toBe(false)
      last.focus()
      expect(document.activeElement).toBe(last)
    })

    it('folds no card that is a link', () => {
      renderBlocks([{ ...ticketCard('Note', '7'), blocks: profile.blocks }])
      expect(screen.getByRole('link').getAttribute('href')).toBe('/field_notes/notes/7')
      expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
    })
  })

  it('shows one card for each thing, under the title', () => {
    const { container } = renderBlocks([
      { block: 'cards', title: 'Peers', cards: [card('peer-7'), card('peer-9')], empty: null },
    ])

    expect(screen.getByText('Peers')).toBeTruthy()
    expect(container.querySelectorAll('ul.dui-cards > li')).toHaveLength(2)
    expect(screen.getByText('peer-7')).toBeTruthy()
    expect(screen.getByText('peer-9')).toBeTruthy()
  })

  it('shows the empty state in place of the cards, under the same title', () => {
    renderBlocks([{ block: 'cards', title: 'Peers', cards: [], empty: nothingYet }])

    expect(screen.getByText('No peer yet')).toBeTruthy()
    expect(screen.getByText('Peers')).toBeTruthy()
  })

  it('renders nothing when it holds nothing and says nothing', () => {
    const { container } = renderBlocks([
      { block: 'cards', title: 'Peers', cards: [], empty: null },
    ])

    expect(container.textContent).toBe('')
  })

  it('makes a linked card the destination, with no Open control', () => {
    renderBlocks([
      {
        block: 'card',
        title: 'Ship the board',
        description: 'DRU-1',
        blocks: [],
        controls: [],
        link: {
          block: 'link',
          label: 'Ship the board',
          page: 'note',
          arguments: { note_id: '7' },
          url: '',
          subject: null,
        },
      },
    ])

    const card = screen.getByText('Ship the board').closest('a')
    expect(card?.getAttribute('href')).toBe('/field_notes/notes/7')
    expect(card?.className).toContain('dui-card')
    expect(screen.queryByText('Open')).toBeNull()
  })

    it('keeps a relative card url in this tab', () => {
    renderBlocks([
      {
        block: 'card',
        title: 'Ship the board',
        description: 'DRU-1',
        blocks: [],
        controls: [],
        link: {
          block: 'link',
          label: 'Ship the board',
          page: '',
          arguments: {},
          url: '/field_notes/notes/7',
          subject: null,
        },
      },
    ])

    const card = screen.getByText('Ship the board').closest('a')
    expect(card?.getAttribute('href')).toBe('/field_notes/notes/7')
    expect(card?.getAttribute('target')).toBeNull()
  })

  it('leaves an /api/ card url to the browser in this tab', () => {
    renderBlocks([
      {
        block: 'card',
        title: 'Connect',
        description: '',
        blocks: [],
        controls: [],
        link: {
          block: 'link',
          label: 'Connect',
          page: '',
          arguments: {},
          url: '/api/oauth/acme/connect',
          subject: null,
        },
      },
    ])

    const card = screen.getByText('Connect').closest('a')
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    card?.dispatchEvent(click)
    expect(click.defaultPrevented).toBe(false)
    expect(card?.getAttribute('href')).toBe('/api/oauth/acme/connect')
    expect(card?.getAttribute('target')).toBeNull()
  })

  it('opens an /api/ card url in a new tab from a page that a message shows', () => {
    renderBlocks(
      [
        {
          block: 'card',
          title: 'Connect',
          description: '',
          blocks: [],
          controls: [],
          link: { block: 'link', label: 'Connect', page: '', arguments: {}, url: '/api/oauth/acme/connect', subject: null },
        },
      ],
      '/notes/7',
    )

    const card = screen.getByText('Connect').closest('a')
    expect(card?.getAttribute('href')).toBe('/api/oauth/acme/connect')
    expect(card?.getAttribute('target')).toBe('_blank')
  })

  it('puts the link on the title when the card also has controls', () => {
    renderBlocks([
      {
        block: 'card',
        title: 'Ship the board',
        description: 'DRU-1',
        blocks: [],
        controls: [
          {
            block: 'link',
            label: 'Archive',
            page: 'notes',
            arguments: {},
            url: '',
            subject: null,
          },
        ],
        link: {
          block: 'link',
          label: 'Ship the board',
          page: 'note',
          arguments: { note_id: '7' },
          url: '',
          subject: null,
        },
      },
    ])

    expect(screen.getByText('Ship the board').closest('a')?.getAttribute('href')).toBe(
      '/field_notes/notes/7',
    )
    expect(screen.getByText('Ship the board').closest('.dui-card')?.tagName).toBe('DIV')
    expect(screen.getByText('Archive').getAttribute('href')).toBe('/field_notes')
    expect(screen.getByText('Archive').className).toContain('dui-action')
  })

  it('stacks cards in one column when layout is stack', () => {
    const { container } = renderBlocks([
      { block: 'cards', title: 'Todo', layout: 'stack', cards: [card('one')], empty: null },
    ])

    expect(container.querySelector('ul.dui-cards')?.className).toContain('dui-cards-stack')
  })

    it('marks a wrap of squares when layout is tiles', () => {
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Sites',
        layout: 'tiles',
        cards: [
          {
            ...card('Ada Cafe'),
            blocks: [{ block: 'text', text: 'Open late on Fridays.' }],
          },
        ],
        empty: null,
      },
    ])

    expect(container.querySelector('ul.dui-cards')?.className).toContain('dui-cards-tiles')
    expect(screen.getByText('Open late on Fridays.')).toBeTruthy()
  })

  it('posts the drop action with the card drag merged in', async () => {
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
      {
        block: 'cards',
        title: 'Done',
        layout: 'stack',
        drop: moveAction('done'),
        cards: [],
        empty: nothingYet,
      },
    ])
    const dt = transfer()
    const dest = container.querySelectorAll('.dui-cards-drop')[1]!
    fireEvent.dragStart(container.querySelector('ul.dui-cards li')!, { dataTransfer: dt })
    fireEvent.dragOver(screen.getByText('No peer yet'), { dataTransfer: dt })
    fireEvent.drop(dest, { dataTransfer: dt })

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith(
      'POST',
      '/api/apps/software_factory/tickets/BOX-1/status',
      { status: 'done' },
    )
  })

  it('takes the next card after the page did not refresh', async () => {
    vi.mocked(api.readPage).mockRejectedValue(new TypeError('Failed to fetch'))
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
      {
        block: 'cards',
        title: 'Done',
        layout: 'stack',
        drop: { ...moveAction('done'), refresh: 'region' },
        cards: [],
        empty: nothingYet,
      },
    ])
    const dropCard = () => {
      const dt = transfer()
      const dest = container.querySelectorAll('.dui-cards-drop')[1]!
      fireEvent.dragStart(container.querySelector('ul.dui-cards li')!, { dataTransfer: dt })
      fireEvent.dragOver(dest, { dataTransfer: dt })
      fireEvent.drop(dest, { dataTransfer: dt })
    }
    dropCard()
    await waitFor(() => expect(api.readPage).toHaveBeenCalled())
    await act(async () => {})
    dropCard()

    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(2))
  })

  it('does not post when the card lands on its own list', () => {
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
    ])
    const dt = transfer()
    fireEvent.dragStart(container.querySelector('ul.dui-cards li')!, { dataTransfer: dt })
    fireEvent.drop(container.querySelector('.dui-cards-drop')!, { dataTransfer: dt })

    expect(callOperation).not.toHaveBeenCalled()
  })

  it('follows the card link on a real click after a drag ends', () => {
    const { container, location } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
    ])
    const item = container.querySelector('ul.dui-cards li')!
    const dt = transfer()
    fireEvent.dragStart(item, { dataTransfer: dt })
    fireEvent.dragEnd(item, { dataTransfer: dt })
    fireEvent.pointerDown(screen.getByText('Ship'))
    fireEvent.click(screen.getByText('Ship'))

    expect(location.history).toEqual(['/field_notes', '/field_notes/notes/7'])
  })

  it('does not follow the card link after a drag', () => {
    const { container, location } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
    ])
    const dt = transfer()
    fireEvent.dragStart(container.querySelector('ul.dui-cards li')!, { dataTransfer: dt })
    fireEvent.click(screen.getByText('Ship'))

    expect(location.history).toEqual(['/field_notes'])
  })

  it('dims the card, then previews it in the list under the pointer', () => {
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
      {
        block: 'cards',
        title: 'Done',
        layout: 'stack',
        drop: moveAction('done'),
        cards: [],
        empty: nothingYet,
      },
    ])
    const dt = transfer()
    const drops = container.querySelectorAll('.dui-cards-drop')
    const source = drops[0]!
    const dest = drops[1]!
    fireEvent.dragStart(source.querySelector('ul.dui-cards li')!, { dataTransfer: dt })

    expect(source.querySelector('.dui-cards-item-dim')).toBeTruthy()
    expect(source.className).toContain('dui-cards-drop-live')
    expect(dest.className).toContain('dui-cards-drop-live')
    expect(container.querySelector('.dui-card-ghost')).toBeNull()
    expect(callOperation).not.toHaveBeenCalled()

    fireEvent.dragOver(dest, { dataTransfer: dt })

    expect(source.querySelector('.dui-cards-item-away')).toBeTruthy()
    expect(dest.querySelector('.dui-card-ghost')?.textContent).toContain('Ship')
    expect(dest.className).toContain('dui-cards-drop-over')
    expect(dest.querySelector('[hidden]')).toBeTruthy()
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('restores the card when the drag ends without a drop', () => {
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
      {
        block: 'cards',
        title: 'Done',
        layout: 'stack',
        drop: moveAction('done'),
        cards: [],
        empty: nothingYet,
      },
    ])
    const dt = transfer()
    const drops = container.querySelectorAll('.dui-cards-drop')
    const source = drops[0]!
    const dest = drops[1]!
    const item = source.querySelector('ul.dui-cards li')!
    fireEvent.dragStart(item, { dataTransfer: dt })
    fireEvent.dragOver(dest, { dataTransfer: dt })
    fireEvent.dragEnd(item, { dataTransfer: dt })

    expect(container.querySelector('.dui-cards-item-dim')).toBeNull()
    expect(container.querySelector('.dui-cards-item-away')).toBeNull()
    expect(container.querySelector('.dui-card-ghost')).toBeNull()
    expect(source.className).not.toContain('dui-cards-drop-live')
    expect(screen.getByText('No peer yet')).toBeTruthy()
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('commits the list that held the placeholder, even if drop lands on a neighbor', async () => {
    const { container } = renderBlocks([
      {
        block: 'cards',
        title: 'Todo',
        layout: 'stack',
        drop: moveAction('todo'),
        cards: [ticketCard('Ship', 'BOX-1')],
        empty: null,
      },
      {
        block: 'cards',
        title: 'Ready for Agent',
        layout: 'stack',
        drop: moveAction('ready_for_agent'),
        cards: [],
        empty: nothingYet,
      },
      {
        block: 'cards',
        title: 'In Progress',
        layout: 'stack',
        drop: moveAction('in_progress'),
        cards: [],
        empty: nothingYet,
      },
    ])
    const dt = transfer()
    const drops = container.querySelectorAll('.dui-cards-drop')
    fireEvent.dragStart(drops[0]!.querySelector('ul.dui-cards li')!, { dataTransfer: dt })
    fireEvent.dragOver(drops[1]!, { dataTransfer: dt })
    fireEvent.drop(drops[2]!, { dataTransfer: dt })

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith(
      'POST',
      '/api/apps/software_factory/tickets/BOX-1/status',
      { status: 'ready_for_agent' },
    )
  })
})
