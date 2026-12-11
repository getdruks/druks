from druks.services.google import GoogleClient


class GoogleDocsClient(GoogleClient):
    """Three calls of the Google Docs API. Each sends Google's JSON as it is, and returns
    Google's answer."""

    async def get_document(self, document_id: str) -> dict:
        return await self.request("GET", f"/v1/documents/{document_id}")

    async def create_document(self, title: str) -> dict:
        return await self.request("POST", "/v1/documents", json={"title": title})

    async def batch_update(self, document_id: str, body: dict) -> dict:
        return await self.request("POST", f"/v1/documents/{document_id}:batchUpdate", json=body)
