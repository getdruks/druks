"""The answer to each error of a route, in web and in the app server."""

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse

from druks.accounts.exceptions import AuthConfigurationError
from druks.api.exceptions import AgentApiError
from druks.app_server.exceptions import InstallError
from druks.browser.exceptions import BrowserApiError
from druks.chat.channels.calls.exceptions import CallsLinkError
from druks.chat.channels.whatsapp.exceptions import WahaError, WhatsAppLinkError
from druks.core.templates import render_page
from druks.durable.exceptions import AgentCallNotFound
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.harnesses.exceptions import AgentConfigError, CatalogError
from druks.manifests.exceptions import ManifestError
from druks.mcp.gateway import exceptions as gate_errors
from druks.services.exceptions import OauthPageError, ServiceManagedError, ServiceNotConnectedError
from druks.services.twilio.exceptions import TwilioError
from druks.settings import get_settings
from druks.ui.exceptions import PageReadError


async def http_exception_handler(request: Request, error: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"error": f"HTTP_{error.status_code}", "detail": error.detail},
        headers=error.headers,
    )


# The one error shape of the agent surface. The messages are for the caller. The
# handler never serializes tracebacks or internals.
async def agent_api_error_handler(request: Request, error: AgentApiError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"code": error.code, "message": str(error), "retryable": error.retryable},
    )


# The engine reports a missing agent call in its own words. Here it becomes the
# wire error of the agent surface, serialized like every other one.
async def agent_call_not_found_handler(request: Request, error: AgentCallNotFound) -> JSONResponse:
    return await agent_api_error_handler(
        request, gate_errors.AgentCallNotFound(error.agent_call_id)
    )


# A missing subject is a 404 here, as it is on the platform's own subject reads.
async def object_not_found_handler(request: Request, error: ObjectNotFound) -> JSONResponse:
    return await http_exception_handler(request, HTTPException(404, str(error)))


async def validation_error_handler(request: Request, error: ValidationError) -> JSONResponse:
    return await http_exception_handler(request, HTTPException(422, str(error)))


# The refusals of a Workflow file that an admin saves or removes, one on each line. A
# file of the manifests folder goes by its name, so no answer shows a path of the server.
async def manifest_error_handler(request: Request, error: ManifestError) -> JSONResponse:
    refusals = str(error).replace(f"{get_settings().manifests_dir}/", "")
    return await http_exception_handler(request, HTTPException(422, refusals))


# Why an install did not take a change of the Workflows page.
async def install_error_handler(request: Request, error: InstallError) -> JSONResponse:
    return await http_exception_handler(request, HTTPException(422, str(error)))


async def permission_denied_handler(request: Request, error: PermissionDenied) -> JSONResponse:
    return await http_exception_handler(request, HTTPException(403, str(error)))


async def page_read_error_handler(request: Request, error: PageReadError) -> JSONResponse:
    logging.getLogger(__name__).exception("page read failed: %s", error)
    return JSONResponse(status_code=500, content={"error": "PAGE_FAILED", "detail": str(error)})


# Auth-mode drift (e.g. none mode grew a second operator account) is an
# operator problem, not a caller problem. The handler logs it loudly and answers 503.
async def auth_configuration_handler(
    request: Request, error: AuthConfigurationError
) -> JSONResponse:
    logging.getLogger(__name__).error("auth configuration failure: %s", error)
    return JSONResponse(status_code=503, content={"error": "HTTP_503", "detail": str(error)})


# A route that resolves a service identity that is not connected raises this,
# directly or through a workflow dispatch. One map here turns it into a 409. No entry
# point carries its own catch.
async def service_not_connected_handler(
    request: Request, error: ServiceNotConnectedError
) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


async def service_managed_handler(request: Request, error: ServiceManagedError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


# A full-page browser navigation reaches the connect and callback doors. A failure
# there renders an operator page, not the JSON envelope that every fetch gets.
async def oauth_page_error_handler(request: Request, error: OauthPageError) -> HTMLResponse:
    # The page reaches only the browser that opened it. The query of a callback holds the
    # code and the state, so the line names the path, not the URL.
    logging.getLogger(__name__).warning(
        "oauth page failure: %s %s: %s", error.status_code, request.url.path, error
    )
    return render_page(
        "service_oauth_error.html", message=str(error), status_code=error.status_code
    )


async def whatsapp_link_handler(request: Request, error: WhatsAppLinkError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


async def waha_error_handler(request: Request, error: WahaError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"error": "HTTP_502", "detail": str(error)})


async def calls_link_handler(request: Request, error: CallsLinkError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


async def twilio_error_handler(request: Request, error: TwilioError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"error": "HTTP_502", "detail": str(error)})


async def catalog_error_handler(request: Request, error: CatalogError) -> JSONResponse:
    detail = f"The provider directory is unreachable: {error.tag}."
    return JSONResponse(status_code=503, content={"error": "HTTP_503", "detail": detail})


async def profile_settings_handler(request: Request, error: AgentConfigError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": "HTTP_422", "detail": str(error)})


# Browser routes raise their typed error and let this name the status. No route
# maps a status by hand.
async def browser_api_error_handler(request: Request, error: BrowserApiError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"error": f"HTTP_{error.status_code}", "detail": str(error)},
    )


async def validation_exception_handler(
    request: Request,
    error: RequestValidationError,
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": "VALIDATION_ERROR",
            "detail": [
                {
                    "loc": list(problem.get("loc", [])),
                    "msg": problem.get("msg", ""),
                    "type": problem.get("type", ""),
                }
                for problem in error.errors()
            ],
        },
    )


async def unhandled_exception_handler(
    request: Request,
    error: Exception,
) -> JSONResponse:
    # Never leak internal error text in the body. Log it and return a generic
    # envelope. Operators read the traceback from the process log. Clients get a
    # stable, scannable code.
    logging.getLogger(__name__).exception(
        "Unhandled exception in %s %s",
        request.method,
        request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "INTERNAL_ERROR", "detail": "Internal server error"},
    )


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(AgentApiError, agent_api_error_handler)
    app.add_exception_handler(AgentCallNotFound, agent_call_not_found_handler)
    app.add_exception_handler(ObjectNotFound, object_not_found_handler)
    app.add_exception_handler(ValidationError, validation_error_handler)
    app.add_exception_handler(ManifestError, manifest_error_handler)
    app.add_exception_handler(InstallError, install_error_handler)
    app.add_exception_handler(PermissionDenied, permission_denied_handler)
    app.add_exception_handler(PageReadError, page_read_error_handler)
    app.add_exception_handler(AuthConfigurationError, auth_configuration_handler)
    app.add_exception_handler(ServiceNotConnectedError, service_not_connected_handler)
    app.add_exception_handler(ServiceManagedError, service_managed_handler)
    app.add_exception_handler(OauthPageError, oauth_page_error_handler)
    app.add_exception_handler(WhatsAppLinkError, whatsapp_link_handler)
    app.add_exception_handler(WahaError, waha_error_handler)
    app.add_exception_handler(CallsLinkError, calls_link_handler)
    app.add_exception_handler(TwilioError, twilio_error_handler)
    app.add_exception_handler(CatalogError, catalog_error_handler)
    app.add_exception_handler(AgentConfigError, profile_settings_handler)
    app.add_exception_handler(BrowserApiError, browser_api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
