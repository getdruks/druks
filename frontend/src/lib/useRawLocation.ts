import { useRouter } from 'wouter'

/** Read encoded paths and queries from the current router, including retained work.
 * The query has no question mark: the location of the browser gives one, and the
 * location of a retained page gives none. */
export function useRawLocation(): { path: string; search: string; base: string } {
  const router = useRouter()
  const usePath = router.hook
  const useSearch = router.searchHook
  const [path] = usePath(router)
  const search = useSearch(router).replace(/^\?/, '')
  return { path, search, base: router.base }
}
