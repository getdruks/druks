from druks import ui
from druks.manifests import actions, pages


@ui.page("/workflows", label="Workflows")
async def workflows() -> ui.Page:
    """The Workflow files that run ``onDemand``, each with its newest run and a form
    that starts it, as ``pages.get_workflow_cards`` says. Every account can start a
    Workflow file, so every account reads the page."""
    files = actions.list_workflow_files()
    manifests = [manifest for _, manifest in files]
    cards, signs_in = await pages.get_workflow_cards(
        None, None, manifests, [started.kind for started, _ in files], {}
    )
    # Core declares no service, so no sign-in link of a service names its page.
    links = [
        ui.Link(
            f"Connect a {service.title} sign-in",
            url=f"/api/oauth/{service.slug}/connect?next=/core/workflows",
        )
        for service in signs_in
    ]
    blocks = [*cards, *links] or [ui.EmptyState("No workflow outside an app runs on demand.")]
    return ui.Page(
        "Workflows",
        description=(
            "Workflows that are not part of an app. Core, the built-in app of Druks, keeps "
            "this page."
        ),
        blocks=blocks,
    )
