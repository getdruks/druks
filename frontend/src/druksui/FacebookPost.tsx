import { httpUrl } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { PostMedia, PostPreview, type PostProps } from './PostPreview'

export function FacebookPost({ account, time, text, file, cover }: PostProps) {
  const { timezone, clockTime } = useFormatters()
  const day = time && new Date(time).toLocaleDateString('en-GB', {
    timeZone: timezone, day: 'numeric', month: 'long',
  })
  return (
    <PostPreview
      network="Facebook"
      account={account}
      audience={
        <>
          {time && <time dateTime={time}>{day} at {clockTime(time)}</time>}
          {time && ' · '}
          Public
        </>
      }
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
