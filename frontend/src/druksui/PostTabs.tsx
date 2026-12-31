import { useId, type ReactNode } from 'react'

import type { AccountCall, AccountCalls } from '../api/types'
import { listKeys, POSTS, usePosts, type PostFile } from './posts'

/** One tab for each post, named for its network and its account, and the panel of the
 * open post, ``current``, which holds ``children``. */
export function PostTabs({ posts, current, onOpen, className, children }: {
  posts: AccountCall[]
  current: AccountCall
  onOpen: (post: AccountCall) => void
  className?: string
  children: ReactNode
}) {
  const id = useId()
  const keys = listKeys(posts)
  return (
    <>
      <div className="druks-tabs" role="tablist" aria-label="Accounts">
        {posts.map((post, index) => (
          <button
            key={keys[index]}
            id={`${id}-${index}`}
            type="button"
            className="druks-tab"
            role="tab"
            aria-selected={post === current}
            aria-controls={`${id}-panel`}
            tabIndex={post === current ? 0 : -1}
            onClick={() => onOpen(post)}
            onKeyDown={(event) => {
              if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
              event.preventDefault()
              const step = event.key === 'ArrowLeft' ? -1 : 1
              const next = (index + step + posts.length) % posts.length
              onOpen(posts[next]!)
              document.getElementById(`${id}-${next}`)!.focus()
            }}
          >
            {POSTS[post.call]!.network} · {post.account}
          </button>
        ))}
      </div>
      <div
        // A drawing starts again when another post opens.
        key={keys[posts.indexOf(current)]}
        role="tabpanel"
        id={`${id}-panel`}
        className={className}
        aria-labelledby={`${id}-${posts.indexOf(current)}`}
      >
        {children}
      </div>
    </>
  )
}

/** ``post`` as its network draws it. ``values`` holds the files that the person picked
 * in a form, which Druks does not hold yet. */
export function Post({ post, values = {} }: { post: AccountCall; values?: Record<string, unknown> }) {
  const { Post: Drawing } = POSTS[post.call]!

  function fileOf(argument: string) {
    const [field] = post.fields[argument] ?? []
    return ((post.values[argument] ?? (field && values[field])) || null) as PostFile | null
  }

  return (
    <Drawing
      account={post.account}
      // A network shows no empty line at the end of a text.
      text={((post.values.text as string | null) ?? '').trimEnd()}
      file={fileOf('file')}
      cover={fileOf('cover')}
    />
  )
}

/** The post on each account that the person picked in the add form, as the form is now. */
export function PostCard({ source, values }: { source: AccountCalls; values: Record<string, unknown> }) {
  const id = useId()
  const isDrawn = source.calls?.some((call) => POSTS[call])
  const { posts = [], current, open } = usePosts(isDrawn ? source : undefined, values)
  if (!isDrawn) return null
  return (
    <aside className="dui-card dui-post-tabs" aria-labelledby={id}>
      <h2 className="dui-card-title" id={id}>Preview</h2>
      {current ? (
        <PostTabs posts={posts} current={current} onOpen={open}>
          <Post post={current} values={values} />
        </PostTabs>
      ) : <p className="dim">Pick an account to see the post.</p>}
    </aside>
  )
}
