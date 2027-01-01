import { Play } from 'lucide-react'
import { useRef, useState, type ReactNode } from 'react'

import { usePickedFile } from '../../lib/usePickedFile'
import type { PostFile } from './posts'
import './PostPreview.css'

/** The frame of a post: who posts it, and a note on what the network can draw another way. */
export function PostPreview({ network, account, audience, note, children, grouped }: {
  grouped?: boolean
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
            {(!grouped || audience) && <div className="dui-post-audience">
              {!grouped && network}{!grouped && audience && ' · '}{audience}
            </div>}
          </div>
        </header>
        {children}
      </article>
      <p>{note}</p>
    </div>
  )
}

export function PostMedia({ network, file, cover }: { network: string; file: PostFile | null; cover: PostFile | null }) {
  if (!file) return null
  const contentType = file instanceof File ? file.type : file.contentType
  if (contentType === 'video/mp4') return <PostVideo file={file} cover={cover} />
  if (contentType.startsWith('image/')) return <PostImage file={file} />
  return <div className="dui-post-empty">{network} cannot show {file.name}.</div>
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
  const [unavailable, setUnavailable] = useState<PostFile>()
  return <>
    <video ref={video} controls preload="metadata" src={getUrl(file)} poster={getUrl(cover)}
      aria-label={file.name} hidden={file === unavailable} onError={() => setUnavailable(file)} />
    {file === unavailable && <div className="dui-post-film" role="img" aria-label={file.name}>
      {cover ? <PostImage file={cover} /> : <div className="dui-post-empty">{file.name}</div>}
      <Play aria-hidden />
    </div>}
  </>
}
