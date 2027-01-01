"""The settings of an app or of a workflow in the app server: what its code says about them."""

import logging

from druks import registry
from druks.apps.exceptions import InvalidSettingsError, SettingRefusedError
from druks.durable.engine import step_session
from druks.workflows import Workflow

from . import calls, schemas
from .errors import get_failure_reason
from .exceptions import CallRefusedError

logger = logging.getLogger(__name__)


async def answer_app_settings(request: schemas.SettingsRequest) -> dict:
    """The answer of the code of the app, or why the settings do not take the value."""
    settings_call = calls.RouteCall(
        # The question has no id, and its answer gives core no actions.
        "",
        label=f"settings of {request.app}",
        app_name=request.app,
        account_id=None,
        overrides=request.overrides,
        agents=[],
        refuses_starts=True,
        caller={},
    )
    calls.current_route_call.set(settings_call)
    app = registry.get_app(request.app)
    try:
        # The code of the app can read its rows.
        async with step_session():
            match request.asks:
                case "value":
                    answer = await app.check_setting(
                        request.field, request.value, is_saving=request.is_saving
                    )
                case "problems":
                    answer = await app.list_settings_problems()
                case "choices":
                    answer = await app.list_setting_choices()
        return {"answer": calls.to_json_value(answer)}
    except InvalidSettingsError as error:
        return {"refused_fields": error.problems}
    except SettingRefusedError as error:
        return {"refusal": str(error)}
    except Exception as error:
        logger.exception("The settings of the app %s failed.", app.name)
        raise CallRefusedError(
            422,
            "settings_failed",
            f"The settings of the app {app.name} failed: {get_failure_reason(error)}",
        ) from error


async def answer_workflow_setting(
    workflow: type[Workflow], request: schemas.SettingsRequest
) -> dict:
    """The value that ``workflow`` takes for a setting, or why it does not take the value."""
    try:
        value = await workflow._check_setting(request.overrides, request.field, request.value)
    except InvalidSettingsError as error:
        return {"refused_fields": error.problems}
    except ValueError as error:
        return {"refusal": str(error)}
    return {"answer": value}
