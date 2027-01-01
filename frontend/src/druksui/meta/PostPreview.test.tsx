import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'

import { PostFigure } from '../PreviewTabs'
import { FacebookPost } from './FacebookPost'
import { InstagramPost } from './InstagramPost'

const picture = { url: '/api/files/1', contentType: 'image/jpeg', name: 'cover.jpg' }

afterEach(cleanup)

it('shows a Facebook post without a file', () => {
  render(<FacebookPost account="Studio" values={{ text: 'Hello' }} />)

  expect(screen.getByText('Facebook · Public')).toBeTruthy()
  expect(screen.getByText('Hello')).toBeTruthy()
  expect(screen.queryByText('No file yet')).toBeNull()
  expect(screen.getByText('Like').closest('[aria-hidden="true"]')).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
})

it('opens the full Instagram caption with its address as plain text', () => {
  const text = 'Read **this**. '.repeat(12) + '\n\nhttps://example.com'
  render(<InstagramPost account="studio" values={{ text, file: picture }} />)

  const post = screen.getByRole('article', { name: 'Preview of the Instagram post' })
  expect(screen.getByRole('img', { name: 'cover.jpg' }).getAttribute('src')).toBe(picture.url)
  expect(post.textContent).not.toContain('https://example.com')
  fireEvent.click(screen.getByRole('button', { name: '… more' }))
  expect(post.textContent).toContain(`studio ${text}`)
  expect(screen.queryByRole('link')).toBeNull()
})

it('shows the empty Instagram frame until the person adds a video with a cover', () => {
  const values = { text: 'Watch', cover: picture }
  const { rerender } = render(<InstagramPost account="studio" values={values} />)
  expect(screen.getByText('No file yet')).toBeTruthy()

  const file = { url: '/api/files/2', contentType: 'video/mp4', name: 'clip.mp4' }
  rerender(<InstagramPost account="studio" values={{ ...values, file }} />)

  const video = screen.getByLabelText('clip.mp4') as HTMLVideoElement
  expect(video.controls).toBe(true)
  expect(video.getAttribute('src')).toBe(file.url)
  expect(video.getAttribute('poster')).toBe(picture.url)
  expect(screen.queryByText('No file yet')).toBeNull()
  fireEvent.error(video)
  expect(video.hidden).toBe(true)
  expect(screen.getByRole('img', { name: 'clip.mp4' }).querySelector('img')?.src).toContain(picture.url)
})

it('names the network once for the group and keeps the first account in the head', () => {
  const accounts = ['News', 'Studio'].map(account => ({ account, service: 'facebook_pages', fields: { text: 'caption' } }))
  render(<PostFigure accounts={accounts} values={{ caption: '**Hello**' }} markdown />)
  expect(screen.getByText('Facebook').tagName).toBe('FIGCAPTION')
  expect(screen.getByText('Public')).toBeTruthy()
  expect(screen.getByRole('article').textContent).toContain('News')
  expect(screen.getByText('Hello')).toBeTruthy()
})
