from pydantic import AliasPath, ConfigDict, Field

from druks.schemas import Schema


class McpConnectionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    app: str = Field(validation_alias=AliasPath("identity", "app"))
