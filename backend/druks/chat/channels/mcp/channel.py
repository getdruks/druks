from sqlalchemy import Numeric, Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.chat.channels.base import Channel
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation
from druks.durable.models import AgentCall, Run
from druks.secrets.models import VaultSecret

from .services import Mcp


class McpChannel(Channel):
    name = ConversationSource.MCP
    service = Mcp
    has_turns = False

    @classmethod
    async def list_costs(cls, session: AsyncSession) -> list[Row]:
        """What the runs of each person cost on each app's MCP connections, for all time. A
        person who started no run has no row."""
        app = VaultSecret.identity["app"].astext
        # Druks sums exact decimals. A sum of floats depends on the order of the rows, so two
        # reads of the same calls could round to different totals.
        cost = func.coalesce(func.sum(AgentCall.cost_usd.cast(Numeric)), 0)
        costs = await session.execute(
            select(app.label("app"), Conversation.user_id, func.round(cost, 4).label("cost_usd"))
            .select_from(Run)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .join(VaultSecret, VaultSecret.id == Conversation.connection_id)
            .outerjoin(AgentCall, AgentCall.run_id == Run.id)
            .where(Conversation.source == cls.name)
            .group_by(app, Conversation.user_id)
            .order_by(app, Conversation.user_id)
        )
        return costs.all()
