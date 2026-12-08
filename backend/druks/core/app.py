from druks.apps import App
from druks.apps.schemas import Operation
from druks.manifests.actions import get_workflow_routes
from druks.schedules.routes import list_operations as list_schedule_operations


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
        """The operations of the app, the start and the repeat of each Workflow file
        that runs ``onDemand``, and the pause and the stop of a repeat. They are not
        routes of this app, and the Workflows page names them, so the shell finds them
        here, at their own paths."""
        found = super().operations() | list_schedule_operations()
        for route in get_workflow_routes().routes:
            found[route.operation_id] = Operation(
                id=route.operation_id, method="POST", path=route.path
            )
        return {name: found[name] for name in sorted(found)}
