from decimal import Decimal

from pydantic import AliasPath, ConfigDict, Field

from druks.schemas import Schema


class McpConnectionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    app: str = Field(validation_alias=AliasPath("identity", "app"))


class McpCostResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    app: str
    user_id: str
    cost_usd: Decimal
