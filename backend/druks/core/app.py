from druks.apps import App
from druks.apps.schemas import Operation
from druks.manifests.actions import get_workflow_routes


class Core(App):
    """The platform's home app: the webhook providers and the platform
    chores (token refresh, stale-call and sandbox-host reaping) — the package
    walk discovers them like any app's capabilities. Its Workflows page lists the
    Workflow files."""

    name = "core"
    icon = "hexagon"
    description = "The platform's own capabilities — chores and webhooks."
    builtin = True

    @classmethod
    def operations(cls):
        """The operations of the app, and the start of each Workflow file that runs
        ``onDemand``. The start is not a route of this app, and the Workflows page names
        it, so the shell finds it here, at its own path."""
        found = super().operations()
        for route in get_workflow_routes().routes:
            found[route.operation_id] = Operation(
                id=route.operation_id, method="POST", path=route.path
            )
        return {name: found[name] for name in sorted(found)}
