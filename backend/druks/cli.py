import argparse
from datetime import date

import druks.settings

from .database import make_app_migration, run_core_migrations, run_migrations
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
    usage_parser = subparsers.add_parser(
        "usage",
        help=(
            "Print what the installation used on each UTC day from --since through "
            "--until, or today, as JSON. Exits non-zero when it cannot give the whole answer."
        ),
    )
    usage_parser.add_argument(
        "--since", required=True, type=date.fromisoformat, help="The first day, as YYYY-MM-DD."
    )
    usage_parser.add_argument(
        "--until", type=date.fromisoformat, help="The last day, included. Not before --since."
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
            "registered App subclass, an /api/apps/<name> router, and its own "
            "Alembic history — bootable once installed."
        ),
    )
    create_app_parser.add_argument(
        "name",
        help=(
            "Lowercase identifier ([a-z][a-z0-9_]*) or its hyphenated spelling "
            "— keys /api/apps/<name> and more."
        ),
    )
    check_parser = subparsers.add_parser("check", help="Check a druks artifact.")
    check_subparsers = check_parser.add_subparsers(dest="artifact", required=True)
    manifest_parser = check_subparsers.add_parser(
        "manifest",
        help=(
            "Check the shape, the names and the scripts of each manifest file: an App, "
            "a Workflow, a Step, a Service or a Watcher. Check only the shape of an Agent "
            "file. Needs no database, except --step."
        ),
    )
    manifest_parser.add_argument("files", nargs="+", metavar="file", help="A manifest file.")
    # --step reads the installed files of the configured install.
    installation_or_step = manifest_parser.add_mutually_exclusive_group()
    installation_or_step.add_argument(
        "--installation",
        metavar="dir",
        help=(
            "A folder with the other manifest files of the installation, as "
            "`druks apps export` writes them. The check reads them together with the "
            "given files."
        ),
    )
    manifest_parser.add_argument(
        "--no-lint",
        action="store_true",
        help="Do not lint the scripts with ruff and shellcheck. The check still parses them.",
    )
    installation_or_step.add_argument(
        "--step",
        metavar="workflow.step",
        help=(
            "After the check, run this step of a workflow of the files on a sample, and print "
            "what it answers. Saves nothing. Needs a configured install and --account."
        ),
    )
    manifest_parser.add_argument(
        "--input",
        metavar="file",
        help='The sample of --step: a JSON file with {"record": {...}, "workflow": {...}}.',
    )
    manifest_parser.add_argument(
        "--account", metavar="username", help="The person of the install who runs --step."
    )
    apps_parser = subparsers.add_parser("apps", help="Install manifest files.")
    apps_subparsers = apps_parser.add_subparsers(dest="action", required=True)
    install_parser = apps_subparsers.add_parser(
        "install",
        help=(
            "Check manifest files and install them. A file replaces the installed file with "
            "its file name, and the one with its kind and name. Each other installed file "
            "stays. When Druks refuses a file, it installs none. A running Druks uses the "
            "files at once, but after a change of an App file run `druks init-db` and "
            "restart it."
        ),
    )
    install_parser.add_argument(
        "paths", nargs="+", metavar="path", help="A manifest file, or a folder of them."
    )
    install_parser.add_argument(
        "--only",
        action="store_true",
        help="Remove each installed file that is not among the given ones.",
    )
    export_parser = apps_subparsers.add_parser(
        "export", help="Write the installed manifest files to a new folder."
    )
    export_parser.add_argument("folder", help="A folder that is empty or does not exist.")
    export_parser.add_argument(
        "--release", metavar="id", help="An older release, from `druks apps releases`."
    )
    apps_subparsers.add_parser(
        "releases", help="List each release: who made it, with what, and why Druks refused it."
    )
    app_parser = check_subparsers.add_parser(
        "app",
        help="Load one installed app and check its contracts. Needs no database.",
    )
    app_parser.add_argument("app", help="The installed app's name.")
    subparsers.add_parser(
        "worker",
        help=(
            "Run the worker: the one process that runs the workflows, the schedules and the "
            "code of the installed apps. The web service forwards to it each request that "
            "needs an app, and answers 503 while no worker runs."
        ),
    )
    args = parser.parse_args()

    # The server module loads the settings itself.
    if args.command == "worker":
        import os

        os.environ["DRUKS_ROLE"] = "worker"
        from .worker import WorkerServer

        WorkerServer().run()
        return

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
        app_name = args.name.replace("-", "_")
        print(f"Created {target}")
        print(f"Next: cd {target.name} && uv sync && uv run druks check app {app_name}")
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

    # An author checks a manifest file with no configured install. Only --step needs one.
    if args.command == "check" and args.artifact == "manifest":
        import asyncio
        import json
        from pathlib import Path

        from .apps import loader
        from .catalog.files import FileSet
        from .manifests.check import check_manifests
        from .manifests.exceptions import ManifestError
        from .manifests.files import ManifestFile

        installation = Path(args.installation) if args.installation else None
        installed = None
        if args.step:
            if not args.account:
                raise SystemExit(
                    "druks check manifest: --step needs --account, the username of the "
                    "person who runs the step."
                )
            if not druks.settings.find_config():
                raise SystemExit(
                    "druks check manifest: --step needs a configured install, because the step "
                    "runs in a box of the install. Run the command where druks.toml is, or "
                    "set DRUKS_CONFIG to its path."
                )
            druks.settings.configure_settings(druks.settings.load_settings())
            release = FileSet.read_current()
            installed = [
                ManifestFile.of_source(file) for file in release.own_files if file.kind != "Agent"
            ]
        paths = [Path(file) for file in args.files]
        # A file names the services and the events of the apps and the services that the
        # installation enables, as the start reads them.
        loader.register_enabled_apps(druks.settings.list_disabled_apps())
        loader.register_enabled_services(druks.settings.list_enabled_services())
        loader.discover_apps()
        try:
            manifests = check_manifests(
                paths, installation=installation, lint=not args.no_lint, installed=installed
            )
        except ManifestError as error:
            raise SystemExit(f"druks check manifest:\n{error}") from error
        for file in args.files:
            print(f"{file}: ok")
        if not args.step:
            return
        from .manifests.steps import check_step

        try:
            sample = json.loads(Path(args.input).read_text()) if args.input else {}
            loader.load_installed_apps(checked=manifests)
            tried = asyncio.run(
                check_step(
                    {path: manifests[path] for path in paths}, args.step, sample, args.account
                )
            )
        except (OSError, json.JSONDecodeError, DruksError) as error:
            raise SystemExit(f"druks check manifest --step: {error}") from error
        if "skipped" in tried:
            print(f"{args.step}: skipped, because {tried['skipped']}")
        elif "prompt" in tried:
            print(f"{args.step}: the prompt that the agent would get, with no call:\n")
            print(tried["prompt"])
            print(f"\nThe answer that the step expects:\n{json.dumps(tried['outputs'], indent=2)}")
        else:
            print(json.dumps(tried["answer"], indent=2))
        return

    settings = druks.settings.load_settings()
    druks.settings.configure_settings(settings)
    druks.settings.setup_logging(settings)
    druks.settings.ensure_data_dirs(settings)

    # It loads no apps, so that a person can replace a file that stops the load.
    if args.command == "apps":
        from .manifests import commands

        raise SystemExit(commands.run(args))

    refused_folder = ""
    if args.command == "init-db":
        import os

        from .apps import loader
        from .manifests import commands

        # Two migrations read the classes of the Python apps. The release that says which files
        # to load is a row of the tables of Druks, so the files load after the migrations.
        loader.register_enabled_apps(druks.settings.list_disabled_apps())
        loader.register_enabled_services(druks.settings.list_enabled_services())
        loader.discover_apps()
        run_core_migrations(settings.database_url.get_secret_value())
        refused_folder = commands.read_first_folder(settings.manifests_dir)
        os.environ["DRUKS_ROLE"] = "worker"

    from .apps.exceptions import AppNotProvided

    try:
        if args.command == "init-db":
            # The import loads the apps, as the start of the worker does, and gives the API
            # that the catalog describes.
            from .api.server import app
        else:
            from .apps.loader import load_installed_apps

            load_installed_apps()
    except AppNotProvided as error:
        if not refused_folder:
            raise
        # The App file can be one of that folder.
        names = ", ".join(error.names)
        raise SystemExit(
            f"{refused_folder}\nUntil then Druks does not start, because druks.toml or a secret "
            f"file configures {names}, and no installed file provides it."
        ) from error

    if args.command == "init-db":
        run_migrations(settings.database_url.get_secret_value())
        commands.write_catalog(app)
        if refused_folder:
            print(refused_folder)
        return

    if args.command == "makemigrations":
        make_app_migration(args.app, args.message, settings.database_url.get_secret_value())
        return

    if args.command == "usage":
        import asyncio

        from .database import create_async_engine_from_url, get_session
        from .usage.reads import list_usage_days
        from .usage.schemas import UsageInstallationResponse

        async def list_days() -> list[dict]:
            engine = create_async_engine_from_url(settings.database_url.get_secret_value())
            try:
                async with get_session(engine) as session:
                    return await list_usage_days(session, since=args.since, until=args.until)
            finally:
                await engine.dispose()

        try:
            days = asyncio.run(list_days())
        except DruksError as error:
            raise SystemExit(f"druks usage: {error}") from error
        print(UsageInstallationResponse(days=days).model_dump_json(by_alias=True))
        return

    if args.command == "sandboxes":
        import asyncio

        from .browser.sessions import BrowserSession
        from .chat.bridge import Bridge
        from .registry import iter_apps
        from .sandbox.templates import prepare_sandbox_templates

        for app in iter_apps():
            app.discover()
        asyncio.run(
            prepare_sandbox_templates(
                extra=(Bridge.sandbox, BrowserSession.sandbox), labels=args.labels
            )
        )
        return

    raise AssertionError(f"Unhandled command: {args.command}")


if __name__ == "__main__":
    main()
