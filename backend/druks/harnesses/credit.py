import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar

from druks.redis import get_client
from druks.secrets.models import VaultSecret

from . import directory

logger = logging.getLogger(__name__)

_CHECK_TIMEOUT_SECONDS = 20.0
# The smallest limit that the OpenAI API takes.
_CHECK_MAX_TOKENS = 16


class CreditAnswer(StrEnum):
    """What a provider said to a check of the credit."""

    ACCEPTED = "accepted"
    REFUSED = "refused"
    # No answer about the credit: no connection, a rate limit, or an API that the check
    # cannot call.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ModelCredit:
    """The credit of an API key for one model. After the provider refuses a call for credit,
    Redis holds the calls of the model on the key, so that no sandbox starts for a call that
    the provider refuses too. A key that a person saves again has no hold."""

    hold_seconds: ClassVar[int] = 60 * 60

    api_key: VaultSecret
    model: str

    @property
    def _hold_key(self) -> str:
        saved_at = self.api_key.updated_at.timestamp()
        return f"credit-hold:{self.api_key.id}:{saved_at}:{self.model}"

    async def get_hold_seconds(self) -> int:
        """How long the calls still wait. 0 when a call can start."""
        return max(await get_client().ttl(self._hold_key), 0)

    async def hold_calls(self) -> None:
        """Hold the calls for an hour, after the provider refused one. The hold keeps what
        the provider says to a check at this time. A little credit can pay for a check and
        not for a call, and then a later check says nothing about the calls."""
        await get_client().set(self._hold_key, await self._check(), ex=self.hold_seconds)

    async def recheck(self) -> bool:
        """Ask the provider again, when it refused the check too. A new refusal holds the
        calls for another hour. An accepted check ends the hold. Return whether it did."""
        answer_at_hold = await get_client().get(self._hold_key)
        if not answer_at_hold or answer_at_hold.decode() != CreditAnswer.REFUSED:
            return False
        answer = await self._check()
        if answer == CreditAnswer.REFUSED:
            await get_client().expire(self._hold_key, self.hold_seconds)
        if answer == CreditAnswer.ACCEPTED:
            await get_client().delete(self._hold_key)
        return answer == CreditAnswer.ACCEPTED

    async def _check(self) -> CreditAnswer:
        """Send the provider one small request on the key. It needs no sandbox."""
        # Pydantic AI takes two seconds to import, and only a refused call needs it.
        from pydantic_ai import ModelQuotaExceededError, ModelRequest  # noqa: PLC0415
        from pydantic_ai.direct import model_request  # noqa: PLC0415

        try:
            async with self._get_client_model() as client_model:
                await model_request(
                    client_model,
                    [ModelRequest.user_text_prompt("Reply with OK.")],
                    model_settings={
                        "max_tokens": _CHECK_MAX_TOKENS,
                        "timeout": _CHECK_TIMEOUT_SECONDS,
                        "max_retries": 0,
                    },
                )
        except ModelQuotaExceededError:
            return CreditAnswer.REFUSED
        except Exception as error:  # noqa: BLE001 — a failed check leaves the hold as it is
            logger.warning(
                "Could not check the credit for %s: %s", self.model, type(error).__name__
            )
            return CreditAnswer.UNKNOWN
        return CreditAnswer.ACCEPTED

    def _get_client_model(self):
        """The model as Pydantic AI calls it."""
        from pydantic_ai import UserError  # noqa: PLC0415
        from pydantic_ai.models import infer_model  # noqa: PLC0415
        from pydantic_ai.models.openai import OpenAIChatModel  # noqa: PLC0415
        from pydantic_ai.providers import infer_provider_class  # noqa: PLC0415
        from pydantic_ai.providers.openai import OpenAIProvider  # noqa: PLC0415

        provider_id, _, model_id = self.model.partition("/")
        key = self.api_key.secrets["value"]
        try:
            return infer_model(
                f"{provider_id}:{model_id}",
                provider_factory=lambda name: infer_provider_class(name)(api_key=key),
            )
        except (ValueError, ImportError, UserError):
            # Pydantic AI does not know the provider by this name, or it needs one more
            # package or setting for it. Most of these APIs take OpenAI's requests.
            api_url = directory.get_api_url(provider_id, self.api_key.identity["settings"])
            return OpenAIChatModel(model_id, provider=OpenAIProvider(base_url=api_url, api_key=key))
