import { httpUrl } from '../../lib/format'
import type { PreviewProps } from '../previews'
import { PostMedia, PostPreview } from './PostPreview'
import { readPost } from './posts'

export function FacebookPost({ account, values, grouped }: PreviewProps) {
  const { text, file, cover } = readPost(values)
  return (
    <PostPreview
      network="Facebook"
      account={account}
      grouped={grouped}
      audience="Public"
      note="Facebook can draw it a little differently."
    >
      {text && <p>
        {text.split(/(https?:\/\/[^\s<>]*[^\s<>.,!?;:)"'\]])/i).map((part, index) =>
          httpUrl(part) && URL.canParse(part)
            ? <a key={index} className="druks-action-link" href={part} target="_blank" rel="noreferrer">{part}</a>
            : part,
        )}
      </p>}
      <PostMedia network="Facebook" file={file} cover={cover} />
      <div className="dui-post-actions" aria-hidden="true">
        <span>Like</span><span>Comment</span><span>Share</span>
      </div>
    </PostPreview>
  )
}
