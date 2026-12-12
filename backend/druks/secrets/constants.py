# A token is handed out with at least this long left before it expires, unless the
# caller asks for longer, so it never expires moments after delivery.
TOKEN_MIN_TTL_SECONDS = 300

# The queued task that ends a revoked OAuth grant at its provider.
REVOKE_GRANT_WORKFLOW = "services.revoke_grant_at_provider"
