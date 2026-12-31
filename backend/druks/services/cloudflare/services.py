from contextlib import suppress

from cloudflare import APIError, AsyncCloudflare, NotFoundError
from pydantic import BaseModel, Field, SecretStr

from druks.services import Resource, ResourceError, Service
from druks.services.exceptions import ServiceConnectError

# Cloudflare refused the request, or the app cannot read the answer.
CLOUDFLARE_ERRORS = (APIError, ResourceError, KeyError, TypeError, ValueError)
COMPATIBILITY_DATE = "2026-10-01"
PLACEHOLDER_SCRIPT = (
    b"export default { fetch: () => new Response("
    b"'<!doctype html><title>Coming soon</title><h1>Coming soon</h1>',"
    b" { headers: { 'content-type': 'text/html' } }) };"
)


class Cloudflare(Service):
    slug = "cloudflare"
    docs = "https://docs.druks.ai/services/cloudflare#connect-cloudflare"
    description = "Hosts the sites that you build."
    host = "api.cloudflare.com"

    class Settings(BaseModel):
        api_token: SecretStr = Field(
            title="API token",
            description="A Cloudflare token for one account with Workers Admin.",
        )

    @classmethod
    async def get_client(cls) -> AsyncCloudflare:
        return AsyncCloudflare(api_token=(await cls.get()).secrets["api_token"])

    @classmethod
    async def query_database(cls, name: str, sql: str, params: list[str]) -> list[dict]:
        """Run one statement on the D1 database called ``name``."""
        account = (await cls.get()).identity["account_id"]
        async with await cls.get_client() as cloudflare:
            database_id = await _get_database_id(cloudflare, account, name)
            if not database_id:
                raise ResourceError("query", f"databases/{name}", "no such database")
            page = await cloudflare.d1.database.query(
                database_id, account_id=account, sql=sql, params=params
            )
        return [dict(row) for row in page.result[0].results or []]

    @classmethod
    async def upload_object(cls, bucket: str, key: str, content: bytes, content_type: str) -> None:
        account = (await cls.get()).identity["account_id"]
        async with await cls.get_client() as cloudflare:
            await cloudflare.r2.buckets.objects.upload(
                key,
                content,
                account_id=account,
                bucket_name=bucket,
                extra_headers={"Content-Type": content_type or "application/octet-stream"},
            )

    class Workers(Resource):
        """One Worker per site, named by the site's id."""

        async def create(self) -> None:
            """A new Worker gets a placeholder deployment, because it answers its
            preview address only once it has one."""
            account = (await self.service.get()).identity["account_id"]
            async with await self.service.get_client() as cloudflare:
                try:
                    await cloudflare.workers.beta.workers.get(self.name, account_id=account)
                except NotFoundError:
                    await cloudflare.workers.beta.workers.create(
                        account_id=account,
                        name=self.name,
                        subdomain={"enabled": True, "previews_enabled": True},
                    )
                # Cloudflare answers every deployable version on the first page and
                # ignores the page number, so paging on would never end.
                page = await cloudflare.workers.scripts.versions.list(
                    self.name, account_id=account, deployable=True
                )
                if page.result.items:
                    return
                version_id = await self._upload_placeholder(cloudflare, account, bindings=[])
                await cloudflare.workers.scripts.deployments.create(
                    self.name,
                    account_id=account,
                    strategy="percentage",
                    versions=[{"version_id": version_id, "percentage": 100}],
                )

        async def update(
            self, *, domain: str | None = None, secrets: dict[str, str] | None = None
        ) -> dict:
            account = (await self.service.get()).identity["account_id"]
            async with await self.service.get_client() as cloudflare:
                if secrets:
                    # A placeholder version that carries the secrets, not deployed. The
                    # next script upload keeps them. Patching the latest version instead
                    # succeeds but binds nothing when that version has no script.
                    await self._upload_placeholder(
                        cloudflare,
                        account,
                        bindings=[
                            {"type": "secret_text", "name": name, "text": text}
                            for name, text in secrets.items()
                        ],
                    )
                    return {}
                await cloudflare.workers.domains.update(
                    account_id=account, hostname=domain, service=self.name
                )
            # Cloudflare writes the DNS record, so the customer does not add one.
            return {"hostname": domain, "cname_target": None}

        async def _upload_placeholder(
            self, cloudflare: AsyncCloudflare, account: str, *, bindings: list[dict]
        ) -> str:
            # The SDK cannot build its model of this answer, so read it raw.
            uploaded = await cloudflare.workers.scripts.versions.with_raw_response.create(
                self.name,
                account_id=account,
                metadata={
                    "main_module": "placeholder.js",
                    "compatibility_date": COMPATIBILITY_DATE,
                    "bindings": bindings,
                },
                files=[("placeholder.js", PLACEHOLDER_SCRIPT, "application/javascript+module")],
            )
            return (await uploaded.json())["result"]["id"]

        async def delete(self) -> None:
            account = (await self.service.get()).identity["account_id"]
            async with await self.service.get_client() as cloudflare:
                with suppress(NotFoundError):
                    await cloudflare.workers.beta.workers.delete(
                        self.name, account_id=account, force=True
                    )

    class Databases(Resource):
        """The site's D1 database. The build agent creates it, named like the Worker."""

        async def delete(self) -> None:
            account = (await self.service.get()).identity["account_id"]
            async with await self.service.get_client() as cloudflare:
                if database_id := await _get_database_id(cloudflare, account, self.name):
                    await cloudflare.d1.database.delete(database_id, account_id=account)

    class Buckets(Resource):
        """The site's R2 bucket for private files. The build agent creates it, named
        like the Worker."""

        async def delete(self) -> None:
            account = (await self.service.get()).identity["account_id"]
            async with await self.service.get_client() as cloudflare:
                with suppress(NotFoundError):
                    # R2 refuses to delete a bucket that still holds an object.
                    async for item in cloudflare.r2.buckets.objects.list(
                        self.name, account_id=account
                    ):
                        await cloudflare.r2.buckets.objects.delete(
                            item.key, account_id=account, bucket_name=self.name
                        )
                    await cloudflare.r2.buckets.delete(self.name, account_id=account)

    @classmethod
    async def verify(cls, settings: Settings) -> dict[str, str]:
        async with AsyncCloudflare(api_token=settings.api_token.get_secret_value()) as cloudflare:
            try:
                accounts = [account async for account in cloudflare.accounts.list()]
            except CLOUDFLARE_ERRORS as error:
                raise ServiceConnectError("Cloudflare did not accept this API token.") from error
            if len(accounts) != 1:
                raise ServiceConnectError(
                    "The Cloudflare token must grant access to exactly one account."
                )
            [account] = accounts

            try:
                subdomain = await cloudflare.workers.subdomains.get(account_id=account.id)
            except CLOUDFLARE_ERRORS as error:
                raise ServiceConnectError(
                    "Cloudflare did not return the account's workers.dev subdomain. The token "
                    "needs Workers Admin, and the account needs a workers.dev subdomain."
                ) from error
        return {
            "account_id": account.id,
            "account_name": account.name,
            "workers_subdomain": subdomain.subdomain,
        }


async def _get_database_id(cloudflare: AsyncCloudflare, account: str, name: str) -> str:
    # D1 matches ``name`` as a substring, so another site's database can come back too.
    async for database in cloudflare.d1.database.list(account_id=account, name=name):
        if database.name == name:
            return database.uuid or ""
    return ""
