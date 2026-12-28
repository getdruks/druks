---
title: "Cache a provider read"
---

Pages reload when a followed event arrives. To avoid a provider request on every reload, cache data the provider can supply again.

```python
history = await NightWatch.get_cached(f"commits:{repo}")
if history is None:
    history = await list_commits(repo)
    await NightWatch.set_cached(f"commits:{repo}", history, ttl=3600)
```

Druks stores JSON values in Redis under the app’s name. **All users of that app share its cache.** Include the account ID in the key when results depend on the caller’s permissions.
A cache miss returns `None`. An empty list can be a valid result.

Set `ttl` in seconds. To clear this entry after a push, call `await NightWatch.clear_cached(f"commits:{repo}")`.
The expiry limits how long other changes go unnoticed.
Redis can discard entries earlier. Keep records your app owns in the database.
