from druks.exceptions import DruksError


class SupabaseError(DruksError):
    """Supabase did not accept a request. The message names the request, the HTTP status, and
    Supabase's error: its code, message, details and hint."""
