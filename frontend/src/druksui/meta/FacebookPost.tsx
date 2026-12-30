import { httpUrl } from '../../lib/format'
import type { PostProps } from '../posts'
import { PostMedia, PostPreview } from './PostPreview'

export function FacebookPost({ account, text, file, cover }: PostProps) {
  return (
    <PostPreview
      network="Facebook"
      account={account}
      audience="Public"
      note="Facebook can draw it a little differently."
    >
      <p>
        {text.split(/(https?:\/\/[^\s<>]*[^\s<>.,!?;:)"'\]])/i).map((part, index) =>
          httpUrl(part) && URL.canParse(part)
            ? <a key={index} className="druks-action-link" href={part} target="_blank" rel="noreferrer">{part}</a>
            : part,
        )}
      </p>
      <PostMedia file={file} cover={cover} />
      <div className="dui-post-actions" aria-hidden="true">
        <span>Like</span><span>Comment</span><span>Share</span>
      </div>
    </PostPreview>
  )
}
