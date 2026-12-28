from enum import StrEnum


class NotificationState(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"
    ACKNOWLEDGED = "acknowledged"


class LoginNoticeReason(StrEnum):
    LOGIN_EXPIRING = "subscription.login_expiring"
    SUBSCRIPTION_DISCONNECTED = "subscription.disconnected"
    SERVICE_SIGNED_OUT = "service.signed_out"
    SHARED_PROFILE_SIGNED_OUT = "browser.shared_profile_signed_out"
