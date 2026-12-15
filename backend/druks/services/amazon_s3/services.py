import re

from aiobotocore.session import ClientCreatorContext, get_session
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, Field, SecretStr, field_validator

from druks.services import Service, ServiceConnectError, auth


class AmazonS3(Service):
    """The installation's access key of an IAM user. It acts in Amazon S3 with each permission of
    the policies of the user, on the buckets of one region."""

    description = (
        "An access key of an IAM user. In the [IAM console](https://console.aws.amazon.com/iam/), "
        "give the user a policy that reaches only the buckets and prefixes of your apps. Then "
        "open the Security credentials of the user, and choose Create access key. Paste the "
        "access key ID and the region of the buckets here. The API key is the secret access key."
    )
    required = False

    class Settings(BaseModel):
        access_key_id: str = Field(
            title="Access key ID",
            description="The ID of the access key, such as AKIAIOSFODNN7EXAMPLE.",
        )
        region: str = Field(
            title="Region",
            description="The code of the AWS Region of the buckets, such as eu-central-1.",
        )
        session_token: SecretStr = Field(
            default=SecretStr(""),
            title="Session token",
            description=(
                "The session token of temporary credentials, such as those of aws sts "
                "get-session-token. Amazon S3 refuses the credentials once they expire. Leave it "
                "empty for the access key of an IAM user. To replace temporary credentials with "
                "such a key, disconnect the card first: on a connected card, an empty field keeps "
                "the stored token."
            ),
        )

        @field_validator("region")
        @classmethod
        def _region_code(cls, region: str) -> str:
            # Each request goes to a host name that holds the region, so the value is a region
            # code with no dot, slash or port.
            if not re.fullmatch(r"[a-z0-9-]+", region):
                raise ValueError(
                    "The region must be the code of an AWS Region, such as eu-central-1."
                )
            return region

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the access key with GetCallerIdentity of AWS STS, which needs no permission, so
        the policy of the key can stay on its buckets. The answer adds no fact to the card."""
        async with get_session().create_client(
            "sts",
            region_name=settings.region,
            aws_access_key_id=settings.access_key_id,
            aws_secret_access_key=settings.api_key.get_secret_value(),
            aws_session_token=settings.session_token.get_secret_value() or None,
        ) as sts:
            try:
                await sts.get_caller_identity()
            except (BotoCoreError, ClientError) as error:
                raise ServiceConnectError(str(error)) from error
        return {}

    @classmethod
    async def get_client(cls) -> ClientCreatorContext:
        """aiobotocore's Amazon S3 client, with the access key, the session token and the region of
        the card. Open it with ``async with await AmazonS3.get_client() as s3``."""
        card = await cls.get()
        return get_session().create_client(
            "s3",
            region_name=card.identity["region"],
            aws_access_key_id=card.identity["access_key_id"],
            aws_secret_access_key=card.secrets["api_key"],
            aws_session_token=card.secrets.get("session_token") or None,
        )
