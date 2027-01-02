import re

from pydantic import BaseModel, Field, field_validator

from druks.services import Service, ServiceConnectError, auth


class Voice(Service):
    description = "The voice model that answers phone calls."
    docs = "https://docs.druks.ai/services/calls#connect-twilio-and-voice"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    class Settings(BaseModel):
        model: str = Field(
            title="Model",
            description=(
                "The vendor and the model, for example openai/gpt-realtime-mini or "
                "google/gemini-2.5-flash-native-audio."
            ),
        )
        voice_name: str = Field(
            "",
            title="Voice name",
            description="The vendor's voice, for example marin or Kore. Empty uses the default.",
        )
        transcription_model: str = Field(
            "gpt-4o-mini-transcribe",
            title="Transcription model",
            description=(
                "Only an OpenAI model uses it. It writes the caller's words as text. Empty "
                "uses gpt-4o-mini-transcribe."
            ),
        )
        languages: str = Field(
            "",
            title="Languages",
            description=(
                "Only an OpenAI model uses it. The languages that callers speak, as two-letter "
                "codes, for example pl, en. The transcription model writes the caller's words "
                "in one of them. Only gpt-transcribe takes more than one. Empty lets the "
                "model guess."
            ),
        )

        @field_validator("languages")
        @classmethod
        def _language_codes(cls, languages: str) -> str:
            # OpenAI refuses a session with a code that it does not know, and the call ends.
            codes = languages.replace(",", " ").split()
            if not all(re.fullmatch(r"[a-z]{2}", code) for code in codes):
                raise ValueError(
                    "Write each language as its two-letter code, such as pl, with commas "
                    "between the codes."
                )
            return ", ".join(codes)

    @classmethod
    async def verify(cls, settings: Settings) -> dict:
        if settings.model.partition("/")[0] in ("openai", "google"):
            return {}
        raise ServiceConnectError(
            "The calls server runs OpenAI and Google models. Write the model as "
            "openai/<model> or google/<model>."
        )
