import { useRef, type ReactNode } from 'react'

import type { FileSummary } from '../api/types'
import { usePickedFile } from '../lib/usePickedFile'
import './PostPreview.css'

/** A file that Druks holds, or one that the person picked and did not send yet. */
export type PostFile = Pick<FileSummary, 'url' | 'contentType' | 'name'> | File

export interface PostProps {
  account: string
  time: string | null
  text: string
  file: PostFile | null
  cover: PostFile | null
}

/** The frame of a post: who posts it, and a note on what the network can draw another way. */
export function PostPreview({ network, account, audience, note, children }: {
  network: string
  account: string
  audience?: ReactNode
  note: string
  children: ReactNode
}) {
  return (
    <div className="dui-post-preview">
      <article aria-label={`Preview of the ${network} post`}>
        <header>
          <span aria-hidden="true">{Array.from(account)[0]}</span>
          <div>
            <strong>{account}</strong>
            {audience && <div className="dui-post-audience">{audience}</div>}
          </div>
        </header>
        {children}
      </article>
      <p>{note}</p>
    </div>
  )
}

export function PostMedia({ file, cover }: Pick<PostProps, 'file' | 'cover'>) {
  if (!file) return null
  const contentType = file instanceof File ? file.type : file.contentType
  return contentType.startsWith('video/') ? <PostVideo file={file} cover={cover} /> : <PostImage file={file} />
}

// A picked file has no address of its own.
function getUrl(file: PostFile | null) {
  return file && !(file instanceof File) ? file.url : undefined
}

function PostImage({ file }: { file: PostFile }) {
  const image = useRef<HTMLImageElement>(null)
  usePickedFile(image, 'src', file)
  return <img ref={image} src={getUrl(file)} alt={file.name} />
}

function PostVideo({ file, cover }: { file: PostFile; cover: PostFile | null }) {
  const video = useRef<HTMLVideoElement>(null)
  usePickedFile(video, 'src', file)
  usePickedFile(video, 'poster', cover)
  return <video ref={video} controls src={getUrl(file)} poster={getUrl(cover)} aria-label={file.name} />
}
