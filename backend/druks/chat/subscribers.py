from dbos import DBOS

from druks.db import db_session
from druks.harnesses.constants import CONNECTED_SIGNAL
from druks.signals import subscribe

from .service import deliver, write_model_message


@subscribe(CONNECTED_SIGNAL)
async def deliver_model_message(*, account_id: str, **_: object) -> None:
    if conversation_id := await write_model_message(db_session(), account_id):
        await DBOS.start_workflow_async(deliver, conversation_id)
