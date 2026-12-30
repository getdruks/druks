import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'

import { PostPreview } from './PostPreview'

const picture = { url: '/api/files/1', contentType: 'image/jpeg', name: 'cover.jpg' }

afterEach(cleanup)

it('shows a Facebook post without a file or a time', () => {
  render(<PostPreview network="facebook" account="Studio" time={null} text="Hello" file={null} cover={null} />)

  expect(screen.getByText('Public')).toBeTruthy()
  expect(screen.getByText('Hello')).toBeTruthy()
  expect(screen.queryByText('No file yet')).toBeNull()
  expect(screen.getByText('Like').closest('[aria-hidden="true"]')).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
})

it('opens the full Instagram caption with its address as plain text', () => {
  const text = 'Read **this**. '.repeat(12) + '\n\nhttps://example.com'
  render(<PostPreview network="instagram" account="studio" time={null} text={text} file={picture} cover={null} />)

  const post = screen.getByRole('article', { name: 'Preview of the Instagram post' })
  expect(screen.getByRole('img', { name: 'cover.jpg' }).getAttribute('src')).toBe(picture.url)
  expect(post.textContent).not.toContain('https://example.com')
  fireEvent.click(screen.getByRole('button', { name: '… more' }))
  expect(post.textContent).toContain(`studio ${text}`)
  expect(screen.queryByRole('link')).toBeNull()
})

it('shows the empty Instagram frame until the person adds a video with a cover', () => {
  const post = { account: 'studio', time: null, text: 'Watch', cover: picture }
  const { rerender } = render(<PostPreview network="instagram" {...post} file={null} />)
  expect(screen.getByText('No file yet')).toBeTruthy()

  const file = { url: '/api/files/2', contentType: 'video/mp4', name: 'clip.mp4' }
  rerender(<PostPreview network="instagram" {...post} file={file} />)

  const video = screen.getByLabelText('clip.mp4') as HTMLVideoElement
  expect(video.controls).toBe(true)
  expect(video.getAttribute('src')).toBe(file.url)
  expect(video.getAttribute('poster')).toBe(picture.url)
  expect(screen.queryByText('No file yet')).toBeNull()
})
