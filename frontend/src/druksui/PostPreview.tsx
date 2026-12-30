import { Heart, MessageCircle, Send } from 'lucide-react'
import { useState } from 'react'

import type { FileSummary } from '../api/types'
import { httpUrl } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import './PostPreview.css'

type PostFile = Pick<FileSummary, 'url' | 'contentType' | 'name'>

const CAPTION_LENGTH = 125

export function PostPreview({ network, account, time, text, file, cover }: {
  network: 'facebook' | 'instagram'
  account: string
  time: string | null
  text: string
  file: PostFile | null
  cover: PostFile | null
}) {
  const { timezone, clockTime } = useFormatters()
  const [isExpanded, setIsExpanded] = useState(false)
  const isFacebook = network === 'facebook'
  const name = isFacebook ? 'Facebook' : 'Instagram'
  const day = time && new Date(time).toLocaleDateString('en-GB', {
    timeZone: timezone, day: 'numeric', month: 'long',
  })
  let caption = text
  if (!isFacebook && !isExpanded && text.length > CAPTION_LENGTH) {
    const start = Array.from(text).slice(0, CAPTION_LENGTH).join('')
    const space = Math.max(start.lastIndexOf(' '), start.lastIndexOf('\n'))
    caption = start !== text && space > 0 ? start.slice(0, space).trimEnd() : start
  }

  return (
    <div className="dui-post-preview">
      <article aria-label={`Preview of the ${name} post`}>
        <header>
          <span aria-hidden="true">{Array.from(account)[0]}</span>
          <div>
            <strong>{account}</strong>
            {isFacebook && (
              <div className="dui-post-audience">
                {time && <time dateTime={time}>{day} at {clockTime(time)}</time>}
                {time && ' · '}
                Public
              </div>
            )}
          </div>
        </header>
        {isFacebook && (
          <p>
            {text.split(/(https?:\/\/[^\s<>]*[^\s<>.,!?;:)"'\]])/i).map((part, index) =>
              httpUrl(part) && URL.canParse(part)
                ? <a key={index} className="druks-action-link" href={part} target="_blank" rel="noreferrer">{part}</a>
                : part,
            )}
          </p>
        )}
        {file?.contentType.startsWith('video/') ? (
          <video controls src={file.url} poster={cover?.url} aria-label={file.name} />
        ) : file && <img src={file.url} alt={file.name} />}
        {isFacebook ? (
          <div className="dui-post-actions" aria-hidden="true">
            <span>Like</span><span>Comment</span><span>Share</span>
          </div>
        ) : (
          <>
            {!file && <div className="dui-post-empty dim">No file yet</div>}
            <div className="dui-post-icons" aria-hidden="true">
              <Heart /><MessageCircle /><Send />
            </div>
            <p>
              <strong>{account}</strong>{' '}{caption}
              {caption !== text && <button type="button" onClick={() => setIsExpanded(true)}>… more</button>}
            </p>
          </>
        )}
      </article>
      <p>{isFacebook
        ? 'Facebook can draw it a little differently.'
        : 'Instagram cuts a long text at “more”, and a link in the text does not open.'}</p>
    </div>
  )
}
