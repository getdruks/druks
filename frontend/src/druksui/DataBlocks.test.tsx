import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api } from '../api/client'
import type { Action, Block, Operation, PageEntry, SubjectStatus, SubjectStatusValue, TableRow, TextValue, Value } from '../api/types'
import { ActionMessageProvider } from '../components/MessageBar'
import { absTime } from '../lib/format'
import { Blocks } from './Blocks'
import { PagesContext } from './pages'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: { callOperation: vi.fn(), readPage: vi.fn(), upload: vi.fn() },
}))

afterEach(cleanup)

const PAGES: PageEntry[] = [
  {
    name: 'note',
    label: 'note',
    path: '/field_notes/notes/{note_id}',
    parent: '',
    subjectType: '',
    order: 0,
  },
]

function renderBlocks(blocks: Block[], operations: Operation[] = [], manifest = false, listPlural?: string) {
  const { hook } = memoryLocation({ path: '/field_notes' })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Router hook={hook}>
        <PagesContext.Provider value={{ app: 'field_notes', pages: PAGES, operations, manifest, listPlural }}>
          <ActionMessageProvider><Blocks blocks={blocks} /></ActionMessageProvider>
        </PagesContext.Provider>
      </Router>
    </QueryClientProvider>,
  )
}

const TEXT: Value = { value: 'text', text: 'peer-7', description: '', link: null, image: null }
const NUMBER: Value = { value: 'number', number: 1234, unit: 'ms', tone: 'neutral' }
const STATUS: Value = { value: 'status', label: 'parked', tone: 'warning', link: null }
const TIME: Value = { value: 'time', when: '2026-08-29T09:14:02Z', empty: '' }

function status(facts: Partial<SubjectStatus>): SubjectStatus {
  return {
    state: null,
    run: null,
    kind: null,
    label: null,
    canRetry: false,
    agent: null,
    gate: null,
    failure: null,
    reason: null,
    triggeredAt: null,
    accountUsername: null,
    phase: null,
    phaseEndsAt: null,
    ...facts,
  }
}

function subjectStatus(facts: Partial<SubjectStatus>): SubjectStatusValue {
  return {
    value: 'subject_status',
    subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
    working: 'auditing',
    default: '',
    status: status(facts),
  }
}

describe('values', () => {
  it('read the same way in facts, metrics, a list, and a table', () => {
    const cells = [TEXT, NUMBER, STATUS, TIME]
    renderBlocks([
      { block: 'facts', title: '', facts: cells.map((value, index) => ({ label: `f${index}`, value })) },
      {
        block: 'metrics',
        title: '',
        metrics: cells.map((value, index) => ({ label: `m${index}`, value, description: '' })),
      },
      { block: 'list', title: '', items: cells },
      {
        block: 'table',
        title: '',
        columns: cells.map((_value, index) => ({ label: `c${index}`, align: 'start' as const })),
        rows: [{ cells, group: '', detail: '', key: '' }],
        empty: null,
        select: '',
        actions: [],
      },
    ])

    expect(screen.getAllByText('peer-7')).toHaveLength(4)
    expect(screen.getAllByText('1,234')).toHaveLength(4)
    expect(screen.getAllByText('parked')).toHaveLength(4)
  })

  it('follows a link out of a table cell', () => {
    renderBlocks([
      {
        block: 'table',
        title: '',
        columns: [{ label: 'Peer', align: 'start' }],
        rows: [
          {
            cells: [
              {
                value: 'text',
                text: 'peer-7',
                description: '',
                link: {
                  block: 'link',
                  label: 'peer-7',
                  page: 'note',
                  arguments: { note_id: '7' },
                  url: '',
                  subject: null,
                },
                image: null,
              },
            ],
            group: '',
            detail: '',
            key: '',
          },
        ],
        empty: null,
        select: '',
        actions: [],
      },
    ])

    expect(screen.getByText('peer-7').getAttribute('href')).toBe('/field_notes/notes/7')
  })

  it('follows a status out to the thing it names', () => {
    renderBlocks([
      {
        block: 'facts',
        title: '',
        facts: [
          {
            label: 'Site',
            value: {
              value: 'status',
              label: 'live',
              tone: 'success',
              link: {
                block: 'link',
                label: 'live',
                page: '',
                arguments: {},
                url: 'https://ada.example',
                subject: null,
              },
            },
          },
        ],
      },
    ])

    const live = screen.getByRole('link', { name: 'live (opens in a new tab)' })
    expect(live.getAttribute('href')).toBe('https://ada.example')
    expect(live.className).toContain('dui-status-success')
    expect(live.getAttribute('title')).toBe('Opens in a new tab')
  })

  it('lets a long status wrap after 24 characters', () => {
    const short = 'a'.repeat(24)
    const long = short + 'b'
    renderBlocks([{ block: 'list', title: '', items: [short, long].map((label) => ({ ...STATUS, label })) }])
    expect(screen.getByText(short).classList.contains('dui-status-wrap')).toBe(false)
    expect(screen.getByText(long).classList.contains('dui-status-wrap')).toBe(true)
  })

  it('lets a cell button ask for confirmation without choosing the row', () => {
    const action: Action = {
      block: 'action',
      label: 'Post',
      operation: 'write_note',
      arguments: {},
      fields: [],
      tone: 'primary',
      confirm: 'Post this note?',
      refresh: 'page',
      link: null,
    }
    renderBlocks(
      [
        {
          block: 'table',
          title: '',
          columns: [
            { label: 'Peer', align: 'start' },
            { label: 'Do', align: 'start' },
          ],
          rows: [
            { cells: [TEXT, STATUS], group: '', detail: 'First peer', key: '' },
            {
              cells: [NUMBER, { value: 'controls', controls: [action] }],
              group: '',
              detail: 'Second peer',
              key: '',
            },
          ],
          empty: null,
          select: '',
          actions: [],
        },
      ],
      [{ id: 'write_note', method: 'POST', path: '/api/field_notes/notes' }],
    )

    const button = screen.getByRole('button', { name: 'Post' })
    expect(fireEvent.keyDown(button, { key: 'Enter' })).toBe(true)
    fireEvent.click(button)

    expect(screen.getByText('Post this note?')).toBeTruthy()
    expect(screen.getByRole('complementary').textContent).toBe('First peer')
  })

  it('sends the checked row keys without changing the open detail', async () => {
    const callOperation = vi.mocked(api.callOperation)
    callOperation.mockResolvedValue(undefined)
    const action: Action = {
      block: 'action',
      label: 'Park',
      operation: 'write_note',
      arguments: {},
      fields: [],
      tone: 'danger',
      confirm: '',
      refresh: 'none',
      link: null,
    }
    renderBlocks(
      [
        {
          block: 'table',
          title: 'Peers',
          columns: [{ label: 'Peer', align: 'start' }],
          rows: [
            { cells: [TEXT], group: '', detail: 'First peer', key: '7' },
            {
              cells: [{ value: 'text', text: 'peer-9', description: '', link: null, image: null }],
              group: '',
              detail: 'Second peer',
              key: '9',
            },
          ],
          empty: null,
          select: 'peer_ids',
          actions: [action],
        },
      ],
      [{ id: 'write_note', method: 'POST', path: '/api/field_notes/notes' }],
    )

    const park = screen.getByRole('button', { name: 'Park' })
    expect((park as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select peer-7' }))
    const checkbox = screen.getByRole('checkbox', { name: 'Select peer-9' })
    fireEvent.keyDown(checkbox, { key: 'Enter' })
    fireEvent.click(checkbox)
    expect(screen.getByRole('complementary').textContent).toBe('First peer')
    expect((park as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(park)

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation.mock.calls[0]?.[2]).toEqual({ peer_ids: ['7', '9'] })
  })

  it('follows a subject link out of a list item', () => {
    renderBlocks([
      {
        block: 'list',
        title: '',
        items: [
          {
            value: 'text',
            text: 'peer-7',
            description: '',
            link: {
              block: 'link',
              label: 'peer-7',
              page: '',
              arguments: {},
              url: '',
              subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
            },
            image: null,
          },
        ],
      },
    ])

    expect(screen.getByText('peer-7').getAttribute('href')).toBe('/field_notes/note/7')
  })

  it('shows a number the way the app gave it', () => {
    renderBlocks([
      {
        block: 'list',
        title: '',
        items: [
          { value: 'number', number: 0.0001, unit: '', tone: 'neutral' },
          { value: 'number', number: 1234567.25, unit: '', tone: 'neutral' },
        ],
      },
    ])

    expect(screen.getByText('0.0001')).toBeTruthy()
    expect(screen.getByText('1,234,567.25')).toBeTruthy()
  })

  it('puts only a long or multiline fact under its label', () => {
    const values = ['a'.repeat(40), 'b'.repeat(41), 'one\ntwo']
    const { container } = renderBlocks([{
      block: 'facts', title: '',
      facts: values.map((text, index) => ({
        label: String(index),
        value: { value: 'text', text, description: '', link: null, image: null },
      })),
    }])

    expect(Array.from(container.querySelectorAll('.dui-fact-block dd'), (cell) => cell.textContent)).toEqual(values.slice(1))
    expect(screen.getAllByRole('definition').map((cell) => cell.textContent)).toEqual(values)
  })

  it('leaves the status empty in a fact when work has not started', () => {
    renderBlocks([{ block: 'facts', title: '', facts: [{ label: 'Work', value: subjectStatus({}) }] }])

    expect(screen.getByRole('definition').textContent).toBe('')
  })

  it('leaves the status empty in a table when work has finished', () => {
    const finished = subjectStatus({ state: 'finished', triggeredAt: '2026-08-29T09:14:02Z' })
    renderBlocks([
      {
        block: 'table',
        title: '',
        columns: [{ label: 'Peer', align: 'start' }, { label: 'Status', align: 'start' }],
        rows: [{ cells: [TEXT, finished], group: '', detail: '', key: '' }],
        empty: null,
        select: '',
        actions: [],
      },
    ])

    expect(screen.getByRole('cell').textContent).toBe('')
  })

  it('shows only a warning when a question needs an answer', () => {
    const question = subjectStatus({ state: 'parked', gate: 'review', triggeredAt: '2026-08-29T09:14:02Z' })
    renderBlocks([{ block: 'list', title: '', items: [question] }])

    expect(screen.getByRole('listitem').textContent).toBe('Needs you')
    expect(screen.getByText('Needs you').classList.contains('dui-status-warning')).toBe(true)
  })

  it.each(['failed', 'cancelled', 'orphaned'] as const)('distinguishes failure from stopped work for %s', (state) => {
    const work = subjectStatus({
      state, failure: 'The crawl timed out.', triggeredAt: '2026-08-29T09:14:02Z',
    })
    renderBlocks([{ block: 'list', title: '', items: [work] }])

    const label = screen.getByText(state === 'failed' ? 'Failed' : 'Stopped')
    expect(label.classList.contains(state === 'failed' ? 'dui-status-danger' : 'dui-status-stopped')).toBe(true)
    expect(label.classList.contains('dui-status')).toBe(true)
    expect(label.nextElementSibling?.textContent).toBe('The crawl timed out.')
    expect(label.parentElement?.querySelector('time')).toBeNull()
  })

  it('names the running workflow and shows its exact start time on hover', () => {
    const work = subjectStatus({
      state: 'running', kind: 'tracker.scan', label: 'Scout peer', triggeredAt: '2026-08-29T09:14:02Z',
    })
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-08-29T09:16:02Z'))
    try {
      renderBlocks([{ block: 'facts', title: '', facts: [{ label: 'Status', value: { ...work, working: 'Working' } }] }])

      const label = screen.getByText('Working')
      expect(label.className).toBe('dui-status dui-status-active')
      expect(label.nextElementSibling?.textContent).toBe('Scout peer · started 2 min ago')
      const started = screen.getByText('2 min ago')
      expect(started.getAttribute('dateTime')).toBe('2026-08-29T09:14:02Z')
      expect(started.getAttribute('title')).toBe('2026-08-29 09:14:02')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps the app label above the name of a workflow that just started', () => {
    const work = subjectStatus({
      state: 'scheduled', kind: 'tracker.make_roadmap', label: 'Make roadmap', triggeredAt: new Date().toISOString(),
    })
    renderBlocks([{ block: 'list', title: '', items: [work] }])

    expect(screen.getByText('auditing').nextElementSibling?.textContent).toBe('Make roadmap · started just now')
  })

  it('writes the phase of a run that waits, not the app word', () => {
    renderBlocks([
      {
        block: 'list',
        title: '',
        items: [subjectStatus({ state: 'running', run: 'run-1', phase: 'queued_for_vm' })],
      },
    ])

    expect(screen.getByText('Waiting for a sandbox slot…')).toBeTruthy()
    expect(screen.queryByText('auditing')).toBeNull()
  })

  it('shows the app word for a time that has no moment', () => {
    renderBlocks([{ block: 'list', title: '', items: [{ value: 'time', when: null, empty: 'never' }] }])

    expect(screen.getByText('never')).toBeTruthy()
  })

  it('shows no gate controls while no gate is parked', () => {
    const { container } = renderBlocks([
      {
        block: 'gate_controls',
        subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
        status: status({ state: 'running', run: 'run-3' }),
      },
    ])

    expect(container.textContent).toBe('')
  })

  it('shows a time still to come as still to come', () => {
    // Mid-bucket, so the minutes elapsed while the test runs change nothing.
    const ahead = new Date(Date.now() + 90 * 60 * 1000).toISOString()
    renderBlocks([{ block: 'list', title: '', items: [{ value: 'time', when: ahead, empty: '' }] }])

    expect(screen.getByTitle(absTime(ahead)).textContent).toBe('in 1h')
  })

  it('names a value it does not know', () => {
    renderBlocks([
      { block: 'list', title: '', items: [{ value: 'money' } as unknown as Value] },
    ])

    expect(screen.getByRole('alert').textContent).toContain('money')
  })

  it('shows a description under the name it belongs to', () => {
    renderBlocks([
      {
        block: 'facts',
        title: '',
        facts: [
          {
            label: 'Feature',
            value: {
              value: 'text',
              text: 'human-gates',
              description: 'a run waits for a person',
              link: null,
              image: null,
            },
          },
        ],
      },
    ])

    expect(screen.getByText('human-gates')).toBeTruthy()
    expect(screen.getByText('a run waits for a person')).toBeTruthy()
  })

  it('colours a number by its tone', () => {
    const { container } = renderBlocks([
      {
        block: 'metrics',
        title: '',
        metrics: [
          {
            label: 'Needs attention',
            value: { value: 'number', number: 3, unit: '', tone: 'danger' },
            description: '',
          },
        ],
      },
    ])

    expect(container.querySelector('.dui-number-danger')).toBeTruthy()
  })
})

describe('Table', () => {
  const peers: Block = {
    block: 'table',
    title: 'Peers',
    columns: [{ label: 'Peer', align: 'start' }],
    rows: [
      { cells: [TEXT], group: '', detail: '## First peer\n\n[Open the note](/field_notes/notes/7)', key: '' },
      {
        cells: [
          {
            value: 'text',
            text: 'peer-9',
            description: '',
            link: {
              block: 'link',
              label: '',
              page: 'note',
              arguments: { note_id: '9' },
              url: '',
              subject: null,
            },
            image: null,
          },
        ],
        group: '',
        detail: 'Second peer',
        key: '',
      },
    ],
    empty: null,
    select: '',
    actions: [],
  }

  const logo = { id: 'logo', name: 'shop.png', contentType: 'image/png', size: 32, url: '/api/files/logo' }
  const shop: TextValue = {
    ...TEXT,
    text: 'Shop',
    link: { block: 'link', label: '', page: 'note', arguments: { note_id: '9' }, url: '', subject: null },
  }

  it('uses the whole number column and shows empty values on generated pages', () => {
    const row = { cells: [TEXT, NUMBER], group: '', detail: '', key: '' }
    renderBlocks([{ ...peers, columns: [...peers.columns, { label: 'Time', align: 'end' }], rows: [
      row,
      { ...row, cells: [{ ...TEXT, text: '' }, { ...NUMBER, number: -1.234 }] },
    ] }], [], true)
    expect(screen.getByText('1,234.00')).toBeTruthy()
    expect(screen.getByText('−1.234')).toBeTruthy()
    expect(screen.getByText('Not set')).toBeTruthy()
  })

  it('links plain contact details and keeps the address behind a short label', () => {
    const items = ['https://www.example.org/news', 'Ana, ana@example.org', '+1 (415) 555-1234'].map((text) => ({ ...TEXT, text }))
    items.push({ ...TEXT, text: 'Gallery', description: 'https://www.example.org/gallery' })
    renderBlocks([{ block: 'list', title: '', items }], [], true)
    expect(screen.getByText('example.org/gallery').getAttribute('href')).toBe('https://www.example.org/gallery')
    expect(screen.getByText('example.org/news').getAttribute('href')).toBe('https://www.example.org/news')
    expect(screen.getByText('ana@example.org').getAttribute('href')).toBe('mailto:ana@example.org')
    expect(screen.getByText('+1 (415) 555-1234').getAttribute('href')).toBe('tel:+14155551234')
  })

  it('names the approval, its reader and the decision', () => {
    const items = [
      subjectStatus({ state: 'parked', gate: 'ask', isApproval: true }),
      subjectStatus({ state: 'parked', gate: 'ask', waitingFor: 'ana@example.org' }),
      subjectStatus({ state: 'finished', approved: false }),
    ]
    renderBlocks([{ block: 'list', title: '', items }], [], true)
    expect(screen.getByText('Needs your approval')).toBeTruthy()
    expect(screen.getByText('Waiting for ana')).toBeTruthy()
    expect(screen.getByText('Rejected')).toBeTruthy()
  })

  it('shows only Failed in the state cell when the title gives the reason', () => {
    const failure = 'The estimate is missing.'
    const state = {
      ...subjectStatus({ state: 'failed', failure }),
      subject: { subjectApp: 'field_notes', subjectType: 'product', subjectId: '7' },
    }
    const title: TextValue = {
      ...TEXT,
      text: 'Desk',
      description: failure,
      link: { block: 'link', label: '', page: '', arguments: {}, url: '', subject: state.subject },
    }
    renderBlocks([{
      ...peers,
      title: 'Products',
      columns: [{ label: 'Product', align: 'start' }, { label: 'Status', align: 'start' }],
      rows: [{ cells: [title, state], group: '', detail: '', key: '' }],
    }])

    expect(screen.getByRole('link', { name: 'Desk' }).nextElementSibling?.textContent).toBe(failure)
    expect(screen.getByRole('cell').textContent).toBe('Failed')
  })

  it('keeps the reason in the state cell when the title links to a subject of another app', () => {
    const failure = 'The estimate is missing.'
    const state = {
      ...subjectStatus({ state: 'failed', failure }),
      subject: { subjectApp: 'field_notes', subjectType: 'product', subjectId: '7' },
    }
    const title: TextValue = {
      ...TEXT,
      text: 'Desk',
      description: failure,
      link: {
        block: 'link', label: '', page: '', arguments: {}, url: '',
        subject: { ...state.subject, subjectApp: 'catalog' },
      },
    }
    renderBlocks([{
      ...peers,
      title: 'Products',
      columns: [{ label: 'Product', align: 'start' }, { label: 'Status', align: 'start' }],
      rows: [{ cells: [title, state], group: '', detail: '', key: '' }],
    }])

    expect(screen.getByRole('cell').textContent).toBe(`Failed${failure}`)
  })

  it('starts each group of adjacent rows with a header across all columns, which keeps its link', () => {
    const row = { cells: [TEXT, NUMBER], group: '', detail: '', key: '' }
    renderBlocks([{
      ...peers,
      columns: [...peers.columns, { label: 'Count', align: 'end' }],
      rows: ['New', 'New', shop, { ...shop }, 'New'].map((group) => ({ ...row, group })),
    }])

    const headers = screen.getAllByRole('rowheader').filter((header) => header.getAttribute('scope') === 'rowgroup')
    expect(headers.map((header) => header.textContent)).toEqual(['New', 'Shop', 'New'])
    expect(headers[0]?.getAttribute('colspan')).toBe('2')
    expect(screen.getByRole('link', { name: 'Shop' }).getAttribute('href')).toBe('/field_notes/notes/9')
  })

  it('heads and names a row with its title, also when another column stands first', () => {
    renderBlocks([{
      ...peers,
      columns: [{ label: 'Count', align: 'end' }, ...peers.columns],
      rows: [{ cells: [NUMBER, { ...shop, isTitle: true }], group: '', detail: 'A shop', key: '' }],
    }])
    const head = screen.getByRole('rowheader')
    expect(head.textContent).toBe('Shop')
    expect(within(head).getByRole('button', { name: 'Show details for Shop' })).toBeTruthy()
  })

  it('shows the small copy of the picture before the title and the description below it', () => {
    const value = { ...shop, image: logo, description: 'Stage: Ready' }
    renderBlocks([{ ...peers, rows: [{ cells: [value], group: '', detail: '', key: '' }] }])

    const name = screen.getByRole('link', { name: 'Shop' })
    expect(name.parentElement?.previousElementSibling?.getAttribute('src')).toBe('/api/files/logo/thumbnail')
    expect(name.nextElementSibling?.textContent).toBe('Stage: Ready')
  })

  it('shows the picture mark when the small copy is missing', () => {
    const { container } = renderBlocks([{ ...peers, rows: [{ cells: [{ ...shop, image: logo }], group: '', detail: '', key: '' }] }])
    fireEvent.error(container.querySelector('img')!)
    expect(screen.getByRole('img', { name: logo.name }).querySelector('svg')).toBeTruthy()
    expect(container.querySelector('img')).toBeNull()
  })

  it('shows a play mark for a video', () => {
    const video = { ...logo, name: 'intro.mp4', contentType: 'video/mp4' }
    renderBlocks([{ ...peers, rows: [{ cells: [{ ...shop, image: video }], group: '', detail: '', key: '' }] }])
    expect(screen.getByRole('img', { name: video.name }).querySelector('.lucide-play')).toBeTruthy()
  })

  it('reserves an empty square only in the column with pictures', () => {
    const { container } = renderBlocks([{
      ...peers,
      columns: [...peers.columns, { label: 'City', align: 'start' }],
      rows: [shop, { ...shop, image: logo }].map((value) => ({ cells: [value, TEXT], group: '', detail: '', key: '' })),
    }])
    expect(container.querySelectorAll('th .dui-thumbnail[aria-hidden]')).toHaveLength(1)
    expect(container.querySelector('td .dui-thumbnail')).toBeNull()
  })

  it('shows three chips and opens the remaining links after the count in keyboard order', () => {
    const chips = [{ ...shop, image: logo }, ...['Market', 'Office', 'Desk', 'Store'].map((text) => ({ ...shop, text }))]
    renderBlocks([{ ...peers, rows: [{ cells: [chips], group: '', detail: '', key: '' }] }])
    const more = screen.getByRole('button', { name: '+2' })
    expect(more.title).toBe('Desk, Store')
    expect(screen.getAllByRole('link')).toHaveLength(3)
    expect(screen.getByRole('link', { name: 'Shop' }).previousElementSibling?.getAttribute('src'))
      .toBe('/api/files/logo/thumbnail')
    fireEvent.click(more)
    const desk = screen.getByRole('link', { name: 'Desk' })
    expect(more.nextElementSibling?.contains(desk)).toBe(true)
    desk.focus()
    expect(document.activeElement).toBe(desk)
    expect(desk.getAttribute('href')).toBe('/field_notes/notes/9')
    fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
    expect(screen.queryByRole('link', { name: 'Desk' })).toBeNull()
  })

  it('shows the app words when it has no rows, and none of its own', () => {
    renderBlocks([
      {
        block: 'table',
        title: 'Peers',
        columns: [{ label: 'Peer', align: 'start' }],
        rows: [],
        empty: { block: 'empty_state', title: 'No peers yet.', description: '', controls: [] },
        select: '',
        actions: [],
      },
    ])

    expect(screen.getByText('No peers yet.')).toBeTruthy()
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('renders nothing at all when the app said nothing', () => {
    const { container } = renderBlocks([
      {
        block: 'table',
        title: 'Peers',
        columns: [{ label: 'Peer', align: 'start' }],
        rows: [],
        empty: null,
        select: '',
        actions: [],
      },
    ])

    expect(container.querySelector('.dui-table-block')).toBeNull()
    expect(screen.queryByText('Peers')).toBeNull()
  })

  it('names the table itself, so a reader can tell it from another', () => {
    renderBlocks([
      {
        block: 'table',
        title: 'Peers',
        columns: [{ label: 'Peer', align: 'start' }],
        rows: [{ cells: [TEXT], group: '', detail: '', key: '' }],
        empty: null,
        select: '',
        actions: [],
      },
    ])

    const heading = screen.getByRole('heading', { level: 2, name: 'Peers 1' })
    expect(heading.compareDocumentPosition(screen.getByRole('table', { name: 'Peers' }))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    )
  })

  it('keeps column headers and labels the value cells for the stacked table', () => {
    const { container } = renderBlocks([
      {
        block: 'table',
        title: '',
        columns: [
          { label: 'Peer', align: 'start' },
          { label: 'Answers', align: 'end' },
        ],
        rows: [{ cells: [TEXT, NUMBER], group: '', detail: '', key: '' }],
        empty: null,
        select: '',
        actions: [],
      },
    ])

    expect(screen.getByRole('cell').getAttribute('data-label')).toBe('Answers')
    expect(screen.getByRole('rowheader').hasAttribute('data-label')).toBe(false)
    expect(screen.getAllByRole('columnheader').map((one) => one.textContent)).toEqual([
      'Peer',
      'Answers',
    ])
    expect(screen.getAllByRole('rowheader').map((one) => one.textContent)).toEqual(['peer-7'])
    expect(container.querySelectorAll('td')[0]?.getAttribute('data-align')).toBe('end')
  })

  it.each([5, 6])('counts %i value columns without the title, run state or trailing action', (count) => {
    const link = { block: 'link', label: '', page: '', arguments: {}, url: '/runs/7', subject: null } as const
    const values = Array.from({ length: count }, (_, index) => ({ ...TEXT, text: String(index).repeat(41) }))
    renderBlocks([{
      block: 'table', title: '', actions: [], select: '', empty: null,
      columns: [
        { label: 'Peer', align: 'start' },
        ...values.map((_, index) => ({ label: `Value ${index}`, align: 'start' as const })),
        { label: 'State', align: 'start' },
        { label: '', align: 'end' },
      ],
      rows: [{
        key: '', group: '', detail: '',
        cells: [TEXT, ...values, subjectStatus({ state: 'parked', gate: 'ask' }), { ...TEXT, text: 'Open', link }],
      }],
    }])
    expect(screen.getByRole('table').hasAttribute('data-wide')).toBe(count === 6)
    expect(screen.getByText('0'.repeat(41)).closest('td')?.hasAttribute('data-long')).toBe(true)
    expect(screen.getByText('Needs you').closest('td')?.hasAttribute('data-label')).toBe(false)
    const open = screen.getByRole('link', { name: 'Open' })
    expect(open.getAttribute('href')).toBe('/runs/7')
    expect(open.classList.contains('druks-button--compact')).toBe(true)
  })

  it('opens the first row that has a detail and skips a row without one', () => {
    const plain = { cells: [NUMBER], group: '', detail: '', key: '' }
    renderBlocks([{ ...peers, rows: [plain, ...peers.rows] }])

    const table = screen.getByRole('table')
    const panel = screen.getByRole('complementary', { name: 'peer-7' })
    expect(table.contains(panel)).toBe(false)
    expect(within(table).getByRole('row', { current: true }).textContent).toBe('peer-7')
    expect(within(within(table).getByRole('row', { name: /1,234/ })).queryByRole('button')).toBeNull()
  })

  it('renders the Markdown heading and link in the detail', () => {
    renderBlocks([peers])

    const panel = screen.getByRole('complementary')
    expect(within(panel).getByRole('heading', { name: 'First peer' })).toBeTruthy()
    expect(within(panel).getByRole('link', { name: 'Open the note' }).getAttribute('href')).toBe(
      '/field_notes/notes/7',
    )
  })

  it('updates the detail and marks the current row on a press of the row', () => {
    renderBlocks([peers])
    const row = screen.getByRole('row', { name: /peer-9/, current: false })
    fireEvent.click(within(row).getByRole('rowheader'))

    expect(screen.getByRole('row', { current: true })).toBe(row)
    expect(screen.getByRole('complementary').textContent).toBe('Second peer')
  })

  it('gives the keyboard one button in the first cell, which opens the detail of the row', () => {
    renderBlocks([peers])
    const row = screen.getByRole('row', { name: /peer-9/ })
    const cell = within(row).getByRole('rowheader')
    const link = within(cell).getByRole('link', { name: 'peer-9' })
    const button = within(cell).getByRole('button', { name: 'Show details for peer-9' })
    expect(button.tagName).toBe('BUTTON')
    expect(button.contains(link) || link.contains(button)).toBe(false)
    expect(row.hasAttribute('tabindex')).toBe(false)
    fireEvent.click(button)

    const panel = screen.getByRole('complementary', { name: 'peer-9' })
    expect(button.getAttribute('aria-controls')).toBe(panel.id)
    expect(screen.getByRole('row', { current: true })).toBe(row)
    expect(panel.textContent).toBe('Second peer')
  })

  it('leaves the detail in place when a person uses a cell link', () => {
    renderBlocks([peers])
    const link = screen.getByRole('link', { name: 'peer-9' })
    expect(fireEvent.keyDown(link, { key: 'Enter' })).toBe(true)
    fireEvent.click(link)

    expect(link.getAttribute('href')).toBe('/field_notes/notes/9')
    expect(screen.getByRole('row', { current: true }).textContent).toBe('peer-7')
  })

  it('shows a panel only for the table with details', () => {
    renderBlocks([
      { ...peers, title: 'Totals', rows: [{ cells: [NUMBER], group: '', detail: '', key: '' }] },
      peers,
    ])

    expect(screen.getByRole('complementary').getAttribute('aria-label')).toBe('peer-7')
  })

  describe('with more than ten rows', () => {
    function peerRows(count: number, isSelectable = false): TableRow[] {
      return Array.from({ length: count }, (_, index) => ({
        cells: [{ value: 'text', text: `Peer ${index + 1}`, description: '', link: null, image: null }],
        group: '',
        detail: `Detail ${index + 1}`,
        key: isSelectable ? String(index + 1) : '',
      }))
    }

    function listShownPeers() {
      return within(screen.getByRole('table')).getAllByRole('row').slice(1).map((row) => row.textContent)
    }

    it('uses the name of the rows in a manifest view with a different title', () => {
      renderBlocks([{ ...peers, title: 'By country', rows: peerRows(25) }], [], true, 'peers')
      expect(screen.getByText('1 to 10 of 25 peers')).toBeTruthy()
    })

    it('shows ten rows at a time, in order, and says which of all the rows', () => {
      renderBlocks([{ ...peers, rows: peerRows(25) }])

      const pager = within(screen.getByRole('navigation', { name: 'Pages of Peers' }))
      expect(pager.getByText('1 to 10 of 25').getAttribute('aria-live')).toBe('polite')
      expect(pager.queryByRole('button', { name: 'Previous' })).toBeNull()
      expect(listShownPeers()).toEqual(Array.from({ length: 10 }, (_, index) => `Peer ${index + 1}`))
      expect(screen.getByRole('heading', { name: 'Peers 25' })).toBeTruthy()

      fireEvent.click(pager.getByRole('button', { name: 'Next' }))
      expect(pager.getByText('11 to 20 of 25')).toBeTruthy()
      expect(pager.getAllByRole('button').map((button) => button.textContent)).toEqual(['Previous', 'Next'])
      expect(listShownPeers()[0]).toBe('Peer 11')

      fireEvent.click(pager.getByRole('button', { name: 'Next' }))
      expect(pager.getByText('21 to 25 of 25')).toBeTruthy()
      expect(pager.queryByRole('button', { name: 'Next' })).toBeNull()
      expect(listShownPeers()).toEqual(['Peer 21', 'Peer 22', 'Peer 23', 'Peer 24', 'Peer 25'])
      expect(screen.getByRole('heading', { name: 'Peers 25' })).toBeTruthy()

      fireEvent.click(pager.getByRole('button', { name: 'Previous' }))
      expect(listShownPeers()[0]).toBe('Peer 11')
    })

    it('has no pager for ten rows, and one below a table with no title for eleven', () => {
      const table = { ...peers, title: '', rows: peerRows(10) }
      const { rerender } = render(<Blocks blocks={[table]} />)
      expect(screen.queryByRole('navigation')).toBeNull()

      rerender(<Blocks blocks={[{ ...table, rows: peerRows(11) }]} />)
      const pager = screen.getByRole('navigation', { name: 'Pages of the table' })
      expect(screen.getByRole('table').compareDocumentPosition(pager)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
      fireEvent.click(within(pager).getByRole('button', { name: 'Next' }))
      expect(listShownPeers()).toEqual(['Peer 11'])
    })

    it('shows the detail of a row of the page that is open', () => {
      renderBlocks([{ ...peers, rows: peerRows(25) }])

      expect(screen.getByRole('complementary').textContent).toBe('Detail 1')
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      expect(screen.getByRole('complementary').textContent).toBe('Detail 11')
      fireEvent.click(screen.getByRole('button', { name: 'Show details for Peer 12' }))
      expect(screen.getByRole('complementary').textContent).toBe('Detail 12')
      fireEvent.click(screen.getByRole('button', { name: 'Previous' }))
      expect(screen.getByRole('complementary').textContent).toBe('Detail 1')
    })

    it('keeps the checked rows of another page, and checks only the rows of the open page at once', () => {
      renderBlocks([{ ...peers, rows: peerRows(11, true), select: 'peer_ids' }])

      fireEvent.click(screen.getByRole('checkbox', { name: 'Select Peer 7' }))
      const selectAll = () => screen.getByRole('checkbox', { name: 'Select all rows' }) as HTMLInputElement
      expect(selectAll().indeterminate).toBe(true)
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      expect(selectAll().indeterminate).toBe(false)
      expect(selectAll().checked).toBe(false)

      fireEvent.click(selectAll())
      expect(screen.getByRole('checkbox', { name: 'Select Peer 11', checked: true })).toBeTruthy()
      fireEvent.click(screen.getByRole('button', { name: 'Previous' }))
      expect(screen.getAllByRole('checkbox', { checked: true }).map((box) => box.getAttribute('aria-label'))).toEqual([
        'Select Peer 7',
      ])

      fireEvent.click(selectAll())
      fireEvent.click(selectAll())
      expect(screen.queryAllByRole('checkbox', { checked: true })).toHaveLength(0)
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      expect(screen.getByRole('checkbox', { name: 'Select Peer 11', checked: true })).toBeTruthy()
    })

    it('starts at the first page when a filter of the page changes', () => {
      const { hook, searchHook, navigate } = memoryLocation({ path: '/field_notes?team=a' })
      render(<Router hook={hook} searchHook={searchHook}><Blocks blocks={[{ ...peers, rows: peerRows(25) }]} /></Router>)
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      expect(screen.getByText('11 to 20 of 25')).toBeTruthy()

      act(() => navigate('/field_notes?team=b'))
      expect(screen.getByText('1 to 10 of 25')).toBeTruthy()
    })

    it('shows the last page when a fresh read has fewer rows than the open page needs', () => {
      const table = { ...peers, rows: peerRows(25) }
      const { rerender } = render(<Blocks blocks={[table]} />)
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))

      rerender(<Blocks blocks={[{ ...table, rows: peerRows(20) }]} />)
      expect(screen.getByText('11 to 20 of 20')).toBeTruthy()
      expect(screen.queryByRole('button', { name: 'Next' })).toBeNull()
    })
  })
})

describe('a collection with nothing in it', () => {
  it('renders nothing rather than a heading over a void', () => {
    const { container } = renderBlocks([
      { block: 'list', title: 'Peers', items: [] },
      { block: 'facts', title: 'About', facts: [] },
      { block: 'metrics', title: 'Today', metrics: [] },
      { block: 'image_gallery', title: 'Shots', images: [] },
      { block: 'columns', blocks: [] },
      { block: 'stack', gap: 'small', blocks: [] },
    ])

    expect(container.textContent).toBe('')
  })
})

describe('Chart', () => {
  it('carries the same numbers as a table for a reader who gets no picture', () => {
    const { container } = renderBlocks([
      {
        block: 'chart',
        kind: 'bar',
        title: 'Answers per day',
        categories: ['Mon', 'Tue'],
        series: [
          { label: 'peer-7', points: [3, 5] },
          { label: 'peer-9', points: [1, 2] },
        ],
        categoryLabel: 'Day',
        valueLabel: 'Answers',
      },
    ])

    const data = screen.getByRole('table')
    expect(within(data).getByText('Day')).toBeTruthy()
    expect(within(data).getByRole('row', { name: /Mon/ })).toBeTruthy()
    expect(within(data).getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      '3',
      '1',
      '5',
      '2',
    ])
    expect(within(data).getByText('Answers per day — Answers')).toBeTruthy()
    expect(container.querySelector('.dui-chart-plot')?.getAttribute('aria-hidden')).toBe('true')
    expect(container.querySelectorAll('.dui-chart-column .dui-chart-bar')).toHaveLength(4)
  })
})

describe('Chart kinds', () => {
  function chart(
    kind: 'line' | 'bar' | 'area' | 'pie',
    points: (number | null)[],
    categories = points.map((_point, index) => "c" + index),
  ): Extract<Block, { block: 'chart' }> {
    return { block: 'chart', kind, title: '', categories, series: [{ label: 'Count', points }], categoryLabel: '', valueLabel: '' }
  }

  it('links the category in the sentence above a single figure', () => {
    const blocks = [chart('line', [12], ['Shop'])]
    const snapshot = {
      title: 'Notes', description: '', controls: [], blocks, follows: null,
      chartOptions: {
        axis: 'name' as const, label: 'Notes by shop', range: '', noun: 'shop', empty: '',
        links: [{ block: 'link' as const, label: '', page: 'note', arguments: { note_id: '9' }, url: '', subject: null }],
      },
    }
    render(<PagesContext.Provider value={{ app: 'field_notes', pages: PAGES, operations: [], snapshot }}>
      <Blocks blocks={blocks} />
    </PagesContext.Provider>)
    expect(screen.getByRole('link', { name: 'Shop' }).getAttribute('href')).toBe('/field_notes/notes/9')
  })

  it('draws signed columns on a stepped axis and leaves zero and gaps empty', () => {
    const { container } = renderBlocks([chart('bar', [10, -5, 0, null])])
    const bars = container.querySelectorAll<HTMLElement>('.dui-chart-column i')
    expect(Array.from(bars).map(bar => [bar.style.bottom, bar.style.height])).toEqual([
      ['33.3333%', '66.6667%'], ['0%', '33.3333%'],
    ])
    expect(Array.from(container.querySelectorAll('.dui-chart-grid')).map(t => t.textContent)).toEqual(['−5', '0', '5', '10'])
    expect(screen.getByRole('cell', { name: 'Not set' })).toBeTruthy()
  })

  it('draws named bars relative to the same zero and preserves identical display names', () => {
    const { container } = renderBlocks([chart('bar', [-2, 6], ['Account removed', 'Account removed'])])
    const bars = container.querySelectorAll<HTMLElement>('.dui-chart-track .dui-chart-bar')
    expect(Array.from(bars).map(bar => [bar.style.left, bar.style.width])).toEqual([['0%', '25%'], ['25%', '75%']])
    expect(screen.getAllByRole('rowheader', { name: 'Account removed' })).toHaveLength(2)
  })

  it.each(['line', 'area'] as const)('breaks a %s across an absent point', kind => {
    const { container } = renderBlocks([chart(kind, [1, 2, null, 0, 2])])
    expect(Array.from(container.querySelectorAll('polyline')).map(line => line.getAttribute('points'))).toEqual(['10,50 30,0', '70,100 90,0'])
    expect(container.querySelectorAll('polygon')).toHaveLength(kind === 'area' ? 2 : 0)
    expect(container.querySelectorAll('.dui-chart-dot')).toHaveLength(4)
  })

  it('uses the tight scale only for a line and preserves tiny and large values', () => {
    const { container } = renderBlocks([chart('line', [99, 100]), chart('area', [1e-8, 1e12])])
    expect(container.querySelector('polyline')?.getAttribute('points')).toBe('25,100 75,0')
    expect(screen.getByRole('cell', { name: '0.00000001' })).toBeTruthy()
    expect(screen.getByRole('cell', { name: '1,000,000,000,000.00' })).toBeTruthy()
  })

  it('writes a sum of fractions without the noise of its last digit', () => {
    renderBlocks([chart('bar', [0.0375 + 0.0125 + 0.1, -0], ['09:00', '10:00'])])
    expect(screen.getAllByRole('cell').map(cell => cell.textContent)).toEqual(['0.15', '0.00'])
  })

  it('writes every step of a crowded axis as a power of ten', () => {
    const { container } = renderBlocks([chart('line', [-1e7, 150000000])])
    expect(Array.from(container.querySelectorAll('.dui-chart-grid'), tick => tick.textContent))
      .toEqual(['−5e+7', '0', '5e+7', '1e+8', '1.5e+8'])
  })

  it('gives no slice the whole beside another slice, and the total the decimals of its values', () => {
    const { container } = renderBlocks([chart('pie', [99.6, 0.1, 0.3])])
    expect(screen.getAllByRole('cell').map(cell => cell.textContent)).toEqual(['99.60', '>99%', '0.10', '<1%', '0.30', '<1%'])
    expect(container.querySelector('.dui-chart-ring')?.textContent).toBe('100.00total')
  })

  it('aligns the grouped columns with their series rows and measures each against the same scale', () => {
    const block = chart('bar', [1, 4], ['West', 'East'])
    block.series.push({ label: 'Goal', points: [2, 0] })
    const { container } = renderBlocks([block])
    expect(Array.from(container.querySelectorAll<HTMLElement>('.dui-chart-group i'), bar => bar.style.height))
      .toEqual(['25%', '50%', '100%'])
    expect(screen.getByRole('table').hasAttribute('data-axis')).toBe(true)
  })

  it('shows seven plots with the same axis and the seven colours in order', () => {
    const block = chart('line', [0, 1])
    block.series = Array.from({ length: 7 }, (_, i) => ({ label: 'Series ' + i, points: [0, i + 1] }))
    const { container } = renderBlocks([block])
    const colours = ['1', '2', '3', '4', '5', '6', '7']
    expect(Array.from(container.querySelectorAll('.dui-chart-plot polyline'), path => path.closest('div')?.dataset.series))
      .toEqual(colours)
    expect(Array.from(container.querySelectorAll('thead .dui-chart-key polyline'), path => path.closest('svg')?.dataset.series))
      .toEqual(colours)
    expect(container.querySelector('polyline')?.getAttribute('points')).toBe('25,100 75,87.5')
  })

  it('shows a ring with cumulative stops and exact shares including zero and below one percent', () => {
    const { container } = renderBlocks([chart('pie', [750, 249, 1, 0])])
    const ring = container.querySelector<HTMLElement>('.dui-chart-ring')!
    expect(ring.textContent).toBe('1,000total')
    expect(ring.style.getPropertyValue('--dui-share1')).toBe('75%')
    expect(ring.style.getPropertyValue('--dui-share2')).toBe('99.9%')
    expect(screen.getAllByRole('cell').map(cell => cell.textContent)).toEqual(['750', '75%', '249', '25%', '1', '<1%', '0', '0%'])
  })

  it('uses bars for negative or long pies and expands all remaining values', () => {
    const { container } = renderBlocks([chart('pie', [-1, 2]), chart('pie', Array(15).fill(1))])
    expect(container.querySelector('.dui-chart-ring')).toBeNull()
    expect(screen.getAllByRole('rowheader')).toHaveLength(14)
    fireEvent.click(screen.getByRole('button', { name: 'Show 3 more' }))
    expect(screen.getAllByRole('rowheader')).toHaveLength(17)
  })

  it('gives a single value as a figure and names a missing or empty series', () => {
    const { container } = renderBlocks([chart('pie', [7]), chart('bar', []), chart('line', [null, null])])
    expect(container.querySelector('.dui-chart-plot, .dui-chart-ring')).toBeNull()
    expect(screen.getByText('7')).toBeTruthy()
    expect(screen.getByText('No values yet.')).toBeTruthy()
    expect(screen.getByText('No values are set.')).toBeTruthy()
  })
})

describe('ImageGallery', () => {
  it('gives every image a focusable link of its own', () => {
    renderBlocks([
      {
        block: 'image_gallery',
        title: 'Shots',
        images: [
          { block: 'image', url: '/api/files/a', alternativeText: 'Login page.', caption: '' },
          { block: 'image', url: '/api/files/b', alternativeText: 'The board.', caption: 'Board' },
        ],
      },
    ])

    const links = screen.getAllByRole('link')
    expect(links.map((link) => link.getAttribute('href'))).toEqual(['/api/files/a', '/api/files/b'])
    expect(screen.getByAltText('The board.')).toBeTruthy()
  })
})

describe('layout', () => {
  it('stacks blocks down the page with the gap the app chose', () => {
    const { container } = renderBlocks([
      { block: 'stack', gap: 'large', blocks: [{ block: 'text', text: 'one' }] },
    ])

    expect(container.querySelector('.dui-stack-large')).toBeTruthy()
    expect(screen.getByText('one')).toBeTruthy()
  })

  it('puts each child of Columns in its own column, nesting included', () => {
    const { container } = renderBlocks([
      {
        block: 'columns',
        blocks: [
          { block: 'text', text: 'left' },
          { block: 'stack', gap: 'small', blocks: [{ block: 'text', text: 'right' }] },
        ],
      },
    ])

    expect(container.querySelectorAll('.dui-column')).toHaveLength(2)
    expect(screen.getByText('left')).toBeTruthy()
    expect(screen.getByText('right')).toBeTruthy()
  })

  it('marks split columns as two panes', () => {
    const { container } = renderBlocks([
      {
        block: 'columns',
        layout: 'split',
        blocks: [
          { block: 'text', text: 'threads' },
          { block: 'text', text: 'reading' },
        ],
      },
    ])

    expect(container.querySelector('.dui-columns-split')).toBeTruthy()
    expect(container.querySelectorAll('.dui-column')).toHaveLength(2)
  })
})

describe('generated sections', () => {
  it('keeps a zero count and folds a long list of missing fields with its edit link', () => {
    const { container } = renderBlocks([{
      block: 'section', name: 'recent', title: 'Recent', count: 0, controls: [], follows: null,
      blocks: [{
        block: 'facts', title: '', facts: [],
        missing: ['Name', 'Phone', 'Address', 'Region', 'Score', 'Owner', 'Photo'],
        fill: { block: 'link', label: 'Fill them in', url: '/edit', page: '', subject: null, arguments: {} },
      }],
    }])
    expect(screen.getByRole('heading', { name: 'Recent 0' })).toBeTruthy()
    const disclosure = container.querySelector('details')!
    expect(disclosure.open).toBe(false)
    fireEvent.click(screen.getByText('7 fields are not filled in'))
    expect(disclosure.open).toBe(true)
    expect(disclosure.textContent).toContain('Score, Owner and Photo')
    expect(screen.getByRole('link').getAttribute('href')).toBe('/edit')
  })

  it('keeps all four questions reachable and the only answer action beside each title', () => {
    const items: TextValue[] = ['One', 'Two', 'Three', 'Four'].map((text) => ({
      ...TEXT, text, meta: 'Review the note', detail: 'Who wrote this?', button: 'Answer',
      link: { block: 'link', url: '/' + text, label: '', page: '', arguments: {}, subject: null },
    }))
    renderBlocks([{ block: 'list', title: '', items }])
    expect(screen.getAllByRole('listitem')).toHaveLength(3)
    fireEvent.click(screen.getByRole('button', { name: 'Show 1 more' }))
    const fourth = within(screen.getAllByRole('listitem')[3]!)
    expect(fourth.getByRole('link', { name: 'Answer' }).getAttribute('href')).toBe('/Four')
    expect(fourth.getByText('Who wrote this?')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
    expect(screen.queryByText('Four')).toBeNull()
  })
})
