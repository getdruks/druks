from druks.exceptions import DruksError


class AppConfigError(DruksError):
    """An app's ``.druks`` config could not be parsed or validated.

    Raised at intake (and by push-time validation) so bad config fails
    loudly where the work starts instead of half-applying."""


class SettingsDeclarationError(DruksError):
    """A ``Settings`` inner class declares a field the settings plane can't render or
    validate — e.g. a nested model. Raised at declaration (app/workflow subclass
    creation) so a bad settings shape fails loudly where it's written, not at the first
    operator PATCH."""


class InvalidSettingsError(DruksError, ValueError):
    """Druks refused the value of a setting. ``owner`` is the name of the app, or the kind of
    the workflow. ``problems`` has a reason for each refused field, and no reason holds a
    secret. It is a ``ValueError`` too, for the callers that show only its text."""

    def __init__(self, owner: str, problems: dict[str, str]) -> None:
        super().__init__("; ".join(f"{field}: {reason}" for field, reason in problems.items()))
        self.owner = owner
        self.problems = problems


class SecretFileError(DruksError):
    """A file ``apps.<name>.<field>`` in DRUKS_SECRETS_DIR names an app that is not
    enabled, a field the app does not declare, or a field that is not a ``Secret``.
    Raised at startup, so a misnamed file never goes unread."""


class SubscriberDeclarationError(DruksError):
    """A subscriber's signature asks for a routing key — one a filter matches on but
    no body is handed. Raised at declaration, so it fails on import instead of
    inside the durable step that publishes the signal."""


class SignalNotJson(DruksError):
    """A signal was published with a value that is not JSON. Raised at the publish, because
    the worker runs the subscribers later and no caller would see it there."""

    def __init__(self, name: str, reason: object) -> None:
        super().__init__(
            f"The signal {name!r} has a value that is not JSON: {reason}. Publish text, numbers, "
            "booleans, None, lists and dicts."
        )


class SignalValueRefused(DruksError):
    """A signal was published with a value that its event class does not take. Raised at the
    publish, as ``SignalNotJson`` is."""

    def __init__(self, name: str, field: str, reason: str) -> None:
        super().__init__(f"The field {field!r} of the event {name!r} does not fit: {reason}.")


class AppLoadError(DruksError):
    """An app could not be loaded, headlessly or at full boot. The concrete
    subclass names the failed stage; nothing raises this base directly."""


class AppNotFound(AppLoadError):
    """No installed app declares the requested name under the
    ``druks.apps`` entry-point group — the package isn't installed."""


class AppNotProvided(AppNotFound):
    """druks.toml or a secret file configures ``names``, and no installed package and no App
    file provides these apps."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__(
            "\n".join(
                f"druks.toml or a secret file configures the app {name!r}, and no installed "
                f"package and no App file provides it. Remove [apps.{name}] and each file "
                f"apps.{name}.*."
                for name in names
            )
        )


class MalformedApp(AppLoadError):
    """The app's entry point resolves to something that isn't an
    ``App`` subclass, or its metadata target can't be resolved at all —
    a packaging mistake, not a runtime error inside the app."""


class AppImportError(AppLoadError):
    """Importing the app's models or capability modules raised. The
    app is installed and well-declared, but its own code failed on
    import — carries the original exception as its cause."""


class AppRouteConflict(AppLoadError):
    """An app mounts a router on a segment the platform serves for every app.
    Raised when the routers are enumerated, so the conflict fails the load
    instead of hiding one route behind the other."""


class AppSubjectContractError(AppLoadError):
    """A declared subject fails the read-side contract: no ``list_summaries()``
    implementation, or it names a reserved segment."""


class AppBotError(AppLoadError):
    """An app's Bot declaration is wrong: an attribute other than ``bot``, or a tool
    name that no route tagged ``bot`` in the app declares."""
