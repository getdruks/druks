import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import type { Block } from '../api/types'
import { Blocks } from './Blocks'
import { PagesContext } from './pages'

afterEach(cleanup)

function renderBlocks(blocks: Block[]) {
  const { hook } = memoryLocation({ path: '/field_notes' })
  return render(
    <Router hook={hook}>
      <PagesContext.Provider value={{ app: 'field_notes', pages: [], operations: [] }}>
        <Blocks blocks={blocks} />
      </PagesContext.Provider>
    </Router>,
  )
}

const ACTIVE = { value: 'status', label: 'active', tone: 'active', link: null } as const
const DONE = { value: 'status', label: 'done', tone: 'success', link: null } as const

describe('SubjectActivity', () => {
  it('shows the lines in the order Druks ordered them, with the mark, note, links and local time', () => {
    renderBlocks([{
      block: 'subject_activity',
      subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
      limit: 3,
      lines: [
        { when: '2026-12-17T09:04:00Z', mark: 'failure', text: 'No paper.' },
        {
          when: '2026-12-17T10:03:00+01:00', mark: 'app', workflow: 'Print',
          text: 'Sent to the [printer](https://example.com/printer).',
          row: { block: 'link', label: 'Draft', page: '', url: '', arguments: {}, subject: { subjectApp: 'field_notes', subjectType: 'copy', subjectId: '8' } },
        },
        {
          when: '2026-12-16T11:20:00Z', mark: 'person',
          text: 'sam@example.com requested changes.', note: 'Add a date.',
        },
      ],
    }])

    const lines = screen.getAllByRole('listitem')
    expect(lines.map((line) => line.dataset.mark)).toEqual(['failure', 'app', 'person'])
    expect(lines[0]?.textContent).toContain('No paper.')
    expect(lines[1]?.textContent).toContain('Thu 17 Dec, 09:03 · Print · Draft')
    expect(screen.getByRole('link', { name: 'printer' }).getAttribute('href')).toBe('https://example.com/printer')
    expect(screen.getByRole('link', { name: 'Draft' }).getAttribute('href')).toBe('/field_notes/copy/8')
    expect(lines[2]?.querySelector('blockquote')?.textContent).toBe('Add a date.')
  })

  it('says so when nothing happened yet', () => {
    renderBlocks([{
      block: 'subject_activity', subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' }, limit: 100, lines: [],
    }])

    expect(screen.getByText('Nothing happened yet.')).toBeTruthy()
  })

  it('shows nothing for a stored block, which has no lines', () => {
    renderBlocks([{ block: 'subject_activity', subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' }, limit: 100 }])

    expect(screen.queryByText('Nothing happened yet.')).toBeNull()
  })
})

describe('Timeline', () => {
  it('shows the items in the order Druks ordered them, each with its day and hour', () => {
    const { container } = renderBlocks([
      {
        block: 'timeline',
        title: 'Sweep',
        items: [
          { when: '2026-08-29T09:00:00Z', title: 'Run started', description: '', status: ACTIVE, link: null },
          {
            when: '2026-08-29T10:00:00Z', title: 'Run finished', description: 'Report needs you', status: DONE, link: null,
            descriptionLink: {
              block: 'link', label: '', page: '', url: '', arguments: {},
              subject: { subjectApp: 'field_notes', subjectType: 'report', subjectId: '4' },
            },
          },
        ],
      },
    ])

    const titles = Array.from(
      container.querySelectorAll('.dui-timeline-title'),
      (item) => item.textContent,
    )
    expect(titles).toEqual(['Run started', 'Run finished'])
    expect(screen.getByText('active')).toBeTruthy()
    expect(Array.from(container.querySelectorAll('time'), (time) => time.textContent)).toEqual([
      'Sat 29 Aug, 09:00', 'Sat 29 Aug, 10:00',
    ])
    expect(screen.getByRole('link', { name: 'Report needs you' }).getAttribute('href')).toBe('/field_notes/report/4')
  })

  it('opens a status link from a timeline item', () => {
    renderBlocks([
      {
        block: 'timeline',
        title: 'Sweep',
        items: [
          {
            when: '2026-08-29T09:00:00Z',
            title: 'Run started',
            description: '',
            status: {
              value: 'status',
              label: 'live',
              tone: 'success',
              link: {
                block: 'link',
                label: 'live',
                page: '',
                arguments: {},
                url: 'https://example.com/run',
                subject: null,
              },
            },
            link: null,
          },
        ],
      },
    ])

    const live = screen.getByRole('link', { name: 'live (opens in a new tab)' })
    expect(live.getAttribute('href')).toBe('https://example.com/run')
    expect(live.className).toContain('dui-status-success')
  })
})

describe('Progress', () => {
  it('reads determinate work as text and as a progress bar', () => {
    renderBlocks([
      { block: 'progress', label: 'Sweeping peers', completed: 3, total: 8, steps: [] },
    ])

    const bar = screen.getByRole('progressbar')
    expect(bar.getAttribute('aria-valuetext')).toBe('3 of 8')
    expect(bar.getAttribute('aria-valuenow')).toBe('3')
    expect(bar.getAttribute('aria-valuemax')).toBe('8')
    expect(screen.getByText('3 of 8')).toBeTruthy()
  })

  it('says so when the end is unknown', () => {
    renderBlocks([{ block: 'progress', label: 'Waiting', completed: null, total: 1, steps: [] }])

    expect(screen.getByRole('progressbar').getAttribute('aria-valuetext')).toBe('still running')
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBeNull()
  })

  it('names each stage and its state inside one group', () => {
    renderBlocks([
      {
        block: 'progress',
        label: 'Stages',
        completed: null,
        total: 1,
        steps: [
          { label: 'plan', status: DONE },
          { label: 'build', status: ACTIVE },
        ],
      },
    ])

    expect(screen.getByText('2 steps')).toBeTruthy()
    expect(screen.getByText('plan')).toBeTruthy()
    expect(screen.getByText('build')).toBeTruthy()
    expect(screen.getByRole('group', { name: 'Stages' })).toBeTruthy()
  })
})

describe('Image', () => {
  it('carries its alternative text and caption', () => {
    renderBlocks([
      {
        block: 'image',
        url: '/api/files/a',
        alternativeText: 'Latency, flat at 40 ms.',
        caption: 'Peer latency',
      },
    ])

    expect(screen.getByAltText('Latency, flat at 40 ms.')).toBeTruthy()
    expect(screen.getByText('Peer latency')).toBeTruthy()
  })

  it('tries again when a snapshot brings a new url', () => {
    const broken: Block = {
      block: 'image',
      url: '/api/files/gone',
      alternativeText: 'The sweep chart.',
      caption: '',
    }
    const { container, rerender } = renderBlocks([broken])
    fireEvent.error(container.querySelector('img')!)
    expect(container.querySelector('img')).toBeNull()

    const { hook } = memoryLocation({ path: '/field_notes' })
    rerender(
      <Router hook={hook}>
        <PagesContext.Provider value={{ app: 'field_notes', pages: [], operations: [] }}>
          <Blocks blocks={[{ ...broken, url: '/api/files/fresh' }]} />
        </PagesContext.Provider>
      </Router>,
    )

    expect(container.querySelector('img')?.getAttribute('src')).toBe('/api/files/fresh')
  })

  it('shows the alternative text when the image does not load', () => {
    const { container } = renderBlocks([
      { block: 'image', url: '/api/files/gone', alternativeText: 'The sweep chart.', caption: '' },
    ])

    fireEvent.error(container.querySelector('img')!)

    expect(screen.getByText('The sweep chart.')).toBeTruthy()
    expect(container.querySelector('img')).toBeNull()
  })
})

describe('Files', () => {
  it('links each file through the platform route and shows its facts', () => {
    renderBlocks([
      {
        block: 'files',
        title: 'Report',
        files: [
          {
            id: 'a',
            name: 'sweep.csv',
            contentType: 'text/csv',
            size: 4211,
            url: '/api/files/a',
          },
        ],
      },
    ])

    expect(screen.getByText('sweep.csv').getAttribute('href')).toBe('/api/files/a')
    expect(screen.getByText('text/csv')).toBeTruthy()
    expect(screen.getByText('4.1 kB')).toBeTruthy()
  })

  it('previews an image file', () => {
    const { container } = renderBlocks([
      {
        block: 'files',
        title: '',
        files: [
          {
            id: 'b',
            name: 'shot.png',
            contentType: 'image/png',
            size: 900,
            url: '/api/files/b',
          },
        ],
      },
    ])

    expect(container.querySelector('.dui-file-kind img')?.getAttribute('src')).toBe('/api/files/b')
    expect(screen.getByText('900 B')).toBeTruthy()
  })
})

describe('Video', () => {
  it('plays the MP4 in the page and links the file for a browser that plays none', () => {
    const { container } = renderBlocks([
      { block: 'video', url: '/api/files/clip', title: 'The launch clip' },
    ])

    const video = container.querySelector('video')!
    expect(video.getAttribute('src')).toBe('/api/files/clip')
    expect(video.controls).toBe(true)
    expect(video.getAttribute('aria-label')).toBe('The launch clip')
    expect(screen.getByRole('link', { name: 'The launch clip' }).getAttribute('href')).toBe(
      '/api/files/clip',
    )
  })
})
