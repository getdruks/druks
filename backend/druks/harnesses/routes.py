from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.accounts.models import Account
from druks.accounts.schemas import AccountResponse
from druks.api.dependencies import SessionDep
from druks.notifications.models import Notification
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.signals import publish

from . import directory
from .connections import connect_key, connect_subscription, connect_token
from .constants import CONNECTED_SIGNAL, MANAGED_KEY_MESSAGE
from .datastructures import CompletedConnect
from .exceptions import ConnectError, KeyCheckError
from .models import ProviderCatalog
from .providers import Provider, get_provider, get_providers, is_registered
from .schemas import (
    ConnectChallengeResponse,
    ProviderCatalogResponse,
    ProviderDirectoryResponse,
    ProviderKeyResponse,
    ProviderResponse,
    ProviderSubscriptionResponse,
)

router = APIRouter(prefix="/api/providers", tags=["providers"])


@router.get(
    "",
    response_model=list[ProviderResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_session_account)],
)
async def list_providers() -> tuple[Provider, ...]:
    return get_providers()


@router.get(
    "/subscriptions",
    response_model=list[ProviderSubscriptionResponse],
    response_model_by_alias=True,
)
async def list_subscriptions(
    session: SessionDep,
    account: Account = Depends(current_session_account),
) -> list[VaultSecret]:
    return await VaultSecret.list_subscriptions(
        session, account_id=account.id, include_revoked=True
    )


@router.get(
    "/keys",
    response_model=list[ProviderKeyResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_session_account)],
)
async def list_keys(session: SessionDep) -> list[VaultSecret]:
    return await VaultSecret.list_keys(session)


@router.get(
    "/catalogs",
    response_model=list[ProviderCatalogResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_session_account)],
)
async def list_catalogs(session: SessionDep) -> list[ProviderCatalog]:
    return await ProviderCatalog.list_all(session)


@router.get(
    "/directory",
    response_model=list[ProviderDirectoryResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_session_account)],
)
async def list_directory() -> list[dict]:
    """The providers an operator can add by key."""
    return directory.list_providers()


def _resolve_provider(provider_id: str) -> Provider:
    try:
        return get_provider(provider_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=f"Unknown provider: {provider_id!r}") from error


@router.post(
    "/{provider_id}/connection/start",
    response_model=ConnectChallengeResponse,
    response_model_by_alias=True,
    response_model_exclude_none=True,
)
async def start_connection(
    provider_id: str, account: Account = Depends(current_session_account)
) -> dict:
    provider = _resolve_provider(provider_id)
    try:
        return await provider.start_connection(account_id=account.id)
    except ConnectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post(
    "/{provider_id}/connection/complete",
    response_model=AccountResponse,
    response_model_by_alias=True,
)
async def complete_connection(
    session: SessionDep,
    provider_id: str,
    account: Account = Depends(current_session_account),
    code: str = Body(..., embed=True),
    flow_id: str = Body(..., embed=True, alias="connectionId"),
) -> AccountResponse:
    provider = _resolve_provider(provider_id)
    try:
        completed = await provider.complete_connection(flow_id=flow_id, pasted=code)
    except ConnectError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _store_connection(session, provider=provider, completed=completed, account=account)


@router.post(
    "/{provider_id}/connection/check",
    response_model=AccountResponse | None,
    response_model_by_alias=True,
)
async def check_connection(
    session: SessionDep,
    provider_id: str,
    account: Account = Depends(current_session_account),
    flow_id: str = Body(..., embed=True, alias="connectionId"),
) -> AccountResponse | None:
    """The connected account after the operator approves. None until then."""
    provider = _resolve_provider(provider_id)
    try:
        completed = await provider.check_connection(flow_id=flow_id)
    except ConnectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if completed:
        return await _store_connection(
            session, provider=provider, completed=completed, account=account
        )


@router.post(
    "/{provider_id}/sign-in/token",
    response_model=ProviderSubscriptionResponse,
    response_model_by_alias=True,
)
async def sign_in_with_token(
    session: SessionDep,
    provider_id: str,
    account: Account = Depends(current_session_account),
    token: str = Body(..., embed=True),
) -> VaultSecret:
    """The requesting account's subscription from a pasted token."""
    provider = _resolve_provider(provider_id)
    try:
        subscription = await connect_token(session, provider, account, token)
    except ConnectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    await publish(CONNECTED_SIGNAL, provider=provider.id, account_id=account.id)
    return subscription


async def _store_connection(
    session: AsyncSession,
    *,
    provider: Provider,
    completed: CompletedConnect,
    account: Account,
) -> AccountResponse:
    if completed.account_id != account.id:
        # A flow never rebinds to another operator.
        raise HTTPException(
            status_code=422,
            detail="This connect was started under a different operator — start it again.",
        )
    response = AccountResponse.model_validate(account)
    await connect_subscription(session, provider, account, completed)
    await publish(CONNECTED_SIGNAL, provider=provider.id, account_id=completed.account_id)
    return response


@router.post(
    "/{provider_id}/key",
    response_model=ProviderKeyResponse,
    response_model_by_alias=True,
)
async def create_key(
    provider_id: str,
    session: SessionDep,
    account: Account = Depends(current_admin_account),
    key: str = Body(..., embed=True),
    settings: dict[str, str] = Body({}, embed=True),
) -> VaultSecret:
    """The installation's key at a provider. A key for a directory provider also adds it,
    and holds the values of the provider's settings."""
    if not (key := key.strip()):
        raise HTTPException(status_code=422, detail="The API key is empty. Paste a key.")
    if is_registered(provider_id):
        provider = get_provider(provider_id)
        if "api_key" in provider.billing_options:
            stored = await connect_key(session, provider, account, key)
            await publish(CONNECTED_SIGNAL, provider=provider_id, account_id=account.id)
            return stored
        raise HTTPException(status_code=422, detail=f"{provider.label} does not accept API keys.")
    audience = Audience.provider(provider_id)
    stored = await VaultSecret.lookup(session, SecretKind.STATIC, audience)
    if stored and stored.is_managed:
        raise HTTPException(status_code=409, detail=MANAGED_KEY_MESSAGE)
    try:
        entry = await directory.add_provider(session, provider_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=f"Unknown provider: {provider_id!r}") from error
    settings = {name: settings.get(name, "").strip() for name in entry["settings"]}
    if all(directory.SETTING_VALUE.fullmatch(value) for value in settings.values()):
        try:
            await directory.check_key(provider_id, key, settings)
        except KeyCheckError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return await VaultSecret.paste(
            session,
            audience,
            key,
            pasted_by=account,
            identity={"settings": settings},
        )
    raise HTTPException(
        status_code=422,
        detail=(
            f"A setting of {entry['label']} is empty or is not a name. Fill in each setting "
            "with letters, digits, '.', '-' and '_' only, not a URL."
        ),
    )


@router.delete("/{provider_id}/key", status_code=204, dependencies=[Depends(current_admin_account)])
async def remove_key(session: SessionDep, provider_id: str) -> None:
    """Removing a directory provider's key also removes the provider."""
    if stored := await VaultSecret.lookup(
        session, SecretKind.STATIC, Audience.provider(provider_id)
    ):
        if stored.is_managed:
            raise HTTPException(status_code=409, detail=MANAGED_KEY_MESSAGE)
        await stored.revoke("user")
    if is_registered(provider_id):
        return
    if catalog := await session.get(ProviderCatalog, provider_id):
        await catalog.delete()
        return
    raise HTTPException(status_code=404, detail=f"Unknown provider: {provider_id!r}")


@router.delete("/{provider_id}/connection", status_code=204)
async def disconnect(
    session: SessionDep, provider_id: str, account: Account = Depends(current_session_account)
) -> None:
    provider = _resolve_provider(provider_id)
    if subscription := await VaultSecret.lookup(
        session, SecretKind.SUBSCRIPTION, Audience.provider(provider.id), account.id
    ):
        await subscription.revoke("user")
        await Notification.resolve_notices(session, account=None, subscription_id=subscription.id)
    # The person's chats follow the team again, and do not fail on a deleted subscription.
    if account.chat_subscription == provider.id:
        await account.update_preferences(chat_subscription=None)
