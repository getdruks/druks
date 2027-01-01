import { Heart, MessageCircle, Send } from 'lucide-react'
import { useState } from 'react'

import type { PreviewProps } from '../previews'
import { PostMedia, PostPreview } from './PostPreview'
import { readPost } from './posts'

const CAPTION_LENGTH = 125

export function InstagramPost({ account, values, grouped }: PreviewProps) {
  const { text, file, cover } = readPost(values)
  const [isExpanded, setIsExpanded] = useState(false)
  let caption = text
  if (!isExpanded && text.length > CAPTION_LENGTH) {
    const start = Array.from(text).slice(0, CAPTION_LENGTH).join('')
    const space = Math.max(start.lastIndexOf(' '), start.lastIndexOf('\n'))
    caption = start !== text && space > 0 ? start.slice(0, space).trimEnd() : start
  }
  return (
    <PostPreview
      network="Instagram"
      account={account}
      grouped={grouped}
      note="Instagram cuts a long text at “more”, and a link in the text does not open."
    >
      {file ? <PostMedia network="Instagram" file={file} cover={cover} /> : <div className="dui-post-empty dim">No file yet</div>}
      <div className="dui-post-icons" aria-hidden="true">
        <Heart /><MessageCircle /><Send />
      </div>
      <p>
        <strong>{account}</strong>{' '}{caption}
        {caption !== text && <button type="button" onClick={() => setIsExpanded(true)}>… more</button>}
      </p>
    </PostPreview>
  )
}
