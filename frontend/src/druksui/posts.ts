import type { ComponentType } from 'react'

import { FacebookPost } from './FacebookPost'
import { InstagramPost } from './InstagramPost'
import type { PostProps } from './PostPreview'

/** The drawing of the post that each call publishes. The shell shows no preview of another call. */
export const POSTS: Partial<Record<string, { network: string; Post: ComponentType<PostProps> }>> = {
  'facebook_pages.publish_post': { network: 'Facebook', Post: FacebookPost },
  'instagram.publish_post': { network: 'Instagram', Post: InstagramPost },
}
