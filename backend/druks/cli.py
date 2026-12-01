import argparse

import druks.settings

from .database import make_app_migration, run_migrations
from .exceptions import DruksError


def main() -> None:
    parser = argparse.ArgumentParser(prog="druks")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init-db")
    makemigrations = subparsers.add_parser(
        "makemigrations",
        help="Autogenerate a migration for an installed app into its own versions/.",
    )
    makemigrations.add_argument("app", help="The installed app's name.")
    makemigrations.add_argument("-m", "--message", default="", help="Revision message (slug).")
    doctor_parser = subparsers.add_parser(
        "doctor",
        help=(
            "Preflight + post-up health checks. Validates the local config "
            "(``.env``, GitHub PEMs, paths) and pings live services (Redis, "
            "the Postgres DB, the sandbox control plane). Exits non-zero on "
            "any failure; safe to run anywhere, anytime."
        ),
    )
    doctor_parser.add_argument(
        "--sandbox",
        action="store_true",
        help=(
            "Also provision a real sandbox VM and exercise dial + reattach "
            "end to end (~90s, one VM-minute). Run after infra or provider "
            "changes; never in cron."
        ),
    )
    sandboxes_parser = subparsers.add_parser("sandboxes", help="Manage sandbox templates.")
    sandboxes_subparsers = sandboxes_parser.add_subparsers(dest="action", required=True)
    sandboxes_subparsers.add_parser(
        "build",
        help=(
            "Pull each declared sandbox's base image and build its template. "
            "Run after every deploy."
        ),
    ).add_argument(
        "labels",
        nargs="*",
        metavar="label",
        help="Build only these templates, by the label the command prints.",
    )
    setup_parser = subparsers.add_parser(
        "setup",
        help=(
            "Create or update druks.toml and render the install .env. "
            "Exits 0 when boot-ready and 3 when gaps remain."
        ),
    )
    setup_parser.add_argument("env_path", help="Path to the rendered .env.")
    setup_parser.add_argument(
        "--provider",
        default="docker",
        help="Fresh-install sandbox provider; ignored when druks.toml exists.",
    )
    setup_parser.add_argument(
        "--home",
        required=True,
        help="HOST home dir (data/credential path defaults render against it).",
    )
    setup_parser.add_argument(
        "--set",
        action="append",
        default=[],
        dest="set_values",
        metavar="KEY.PATH=VALUE",
        help="Set a druks.toml value before rendering; repeat for multiple values.",
    )
    create_parser = subparsers.add_parser("create", help="Scaffold a new druks artifact.")
    create_subparsers = create_parser.add_subparsers(dest="artifact", required=True)
    create_app_parser = create_subparsers.add_parser(
        "app",
        help=(
            "Scaffold a standalone app package in the current directory: a "
            "registered App subclass, an /api/<name> router, and its own "
            "Alembic history — bootable once installed."
        ),
    )
    create_app_parser.add_argument(
        "name",
        help=(
            "Lowercase identifier ([a-z][a-z0-9_]*) or its hyphenated spelling "
            "— keys /api/<name> and more."
        ),
    )
    check_parser = subparsers.add_parser("check", help="Check a druks artifact.")
    check_subparsers = check_parser.add_subparsers(dest="artifact", required=True)
    manifest_parser = check_subparsers.add_parser(
        "manifest",
        help=(
            "Check the shape, the names and the scripts of each manifest file: an App, "
            "a Workflow, a Step, a Service or a Watcher. Needs no database."
        ),
    )
    manifest_parser.add_argument("files", nargs="+", metavar="file", help="A manifest file.")
    manifest_parser.add_argument(
        "--installation",
        metavar="dir",
        help=(
            "The folder of the installed manifest files. The check reads them "
            "together with the given files."
        ),
    )
    manifest_parser.add_argument(
        "--no-lint",
        action="store_true",
        help="Do not lint the scripts with ruff and shellcheck. The check still parses them.",
    )
    app_parser = check_subparsers.add_parser(
        "app",
        help="Load one installed app and check its contracts. Needs no database.",
    )
    app_parser.add_argument("app", help="The installed app's name.")
    args = parser.parse_args()

    # Doctor must run before any shared setup that could itself crash
    # on a misconfigured install — its whole point is to diagnose that
    # crash with a friendly message, so it owns its own settings load.
    if args.command == "doctor":
        # Lazy import so ``druks --help`` doesn't pay for httpx +
        # sqlalchemy startup just to print the subcommand list.
        from . import doctor

        raise SystemExit(doctor.main(sandbox=args.sandbox))

    # Setup runs BEFORE a valid config exists — that's its whole job — so
    # it must not pass through load_settings() below either.
    if args.command == "setup":
        from pathlib import Path

        from . import setup_env

        raise SystemExit(
            setup_env.run_setup(
                Path(args.env_path),
                provider=args.provider,
                home=args.home,
                set_values=tuple(args.set_values),
            )
        )

    # Create scaffolds a new package in cwd — like setup, it must not require a
    # configured install.
    if args.command == "create":
        from pathlib import Path

        from .scaffolding import create_app

        try:
            target = create_app(args.name, Path.cwd())
        except ValueError as error:
            raise SystemExit(f"druks create: {error}") from error
        print(f"Created {target}")
        print(f"Next: cd {target.name} && uv sync && uv run pytest")
        return

    # An app's CI checks it with no configured install.
    if args.command == "check" and args.artifact == "app":
        from .apps.loader import load_app

        try:
            load_app(args.app).routers()
        except DruksError as error:
            raise SystemExit(f"druks check app: {error}") from error
        print(f"{args.app}: ok")
        return

    # An author checks a manifest file with no configured install.
    if args.command == "check" and args.artifact == "manifest":
        from pathlib import Path

        from .apps.loader import discover_apps, register_enabled_apps
        from .manifests.check import check_manifests
        from .manifests.exceptions import ManifestError

        # A file names the services and the events of the apps that the installation
        # enables, as the start reads them.
        register_enabled_apps(druks.settings.load_settings().disabled_apps)
        discover_apps()
        try:
            check_manifests(
                [Path(file) for file in args.files],
                installation=Path(args.installation) if args.installation else None,
                lint=not args.no_lint,
            )
        except ManifestError as error:
            raise SystemExit(f"druks check manifest:\n{error}") from error
        for file in args.files:
            print(f"{file}: ok")
        return

    settings = druks.settings.load_settings()
    druks.settings.configure_settings(settings)
    druks.settings.setup_logging(settings)
    druks.settings.ensure_data_dirs(settings)
    from .apps.loader import load_installed_apps

    load_installed_apps()

    if args.command == "init-db":
        run_migrations(settings.database_url.get_secret_value())
        return

    if args.command == "makemigrations":
        make_app_migration(args.app, args.message, settings.database_url.get_secret_value())
        return

    if args.command == "sandboxes":
        import asyncio

        from .chat.bridge import Bridge
        from .registry import iter_apps
        from .sandbox.templates import prepare_sandbox_templates

        for app in iter_apps():
            app.discover()
        asyncio.run(prepare_sandbox_templates(extra=(Bridge.sandbox,), labels=args.labels))
        return

    raise AssertionError(f"Unhandled command: {args.command}")


if __name__ == "__main__":
    main()
