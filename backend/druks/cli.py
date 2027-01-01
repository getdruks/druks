import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import date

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
            "a Workflow, a Step, a Service or a Watcher. Check only the shape of an Agent "
            "file. Needs no database, except --step."
        ),
    )
    manifest_parser.add_argument("files", nargs="+", metavar="file", help="A manifest file.")
    # --step reads the manifest files of the configured install.
    installation_or_step = manifest_parser.add_mutually_exclusive_group()
    installation_or_step.add_argument(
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
    app_parser = check_subparsers.add_parser(
        "app",
        help="Load one installed app and check its contracts. Needs no database.",
    )
    app_parser.add_argument("app", help="The installed app's name.")
    apps_parser = subparsers.add_parser("apps", help="Run the apps of an installation.")
    apps_subparsers = apps_parser.add_subparsers(dest="action", required=True)
    serve_parser = apps_subparsers.add_parser(
        "serve",
        help=(
            "Serve the app server: load the apps and the manifest files that core sends, and "
            "answer the signed requests of core. Starts no DBOS."
        ),
    )
    serve_parser.add_argument("--host", required=True, help="The address to listen on.")
    serve_parser.add_argument("--port", required=True, type=int, help="The port to listen on.")
    serve_parser.add_argument(
        "--release", required=True, help="The release that the app server serves."
    )
    install_parser = apps_subparsers.add_parser(
        "install",
        help=(
            "Install the manifests folder as it is: Druks checks it, starts a new app server, "
            "changes the tables and moves to the new app server, with no restart."
        ),
    )
    install_parser.add_argument(
        "--confirm",
        action="store_true",
        help="Run the changes of the tables also when Squawk finds a risk in them.",
    )
    install_parser.add_argument(
        "--repository",
        default="",
        help="The https:// address of a Git repository with a Python package to install.",
    )
    install_parser.add_argument(
        "--commit", default="", help="The full id of the commit of --repository."
    )
    install_parser.add_argument(
        "--token-stdin",
        action="store_true",
        help="Read a token for a private --repository from standard input. Druks does not save it.",
    )
    install_parser.add_argument(
        "--remove",
        metavar="package",
        default="",
        help="The name of a Python package to remove, which an earlier install added.",
    )
    args = parser.parse_args()
    if args.command == "apps" and args.action == "install":
        if bool(args.repository) != bool(args.commit):
            install_parser.error("--repository and --commit go together.")
        if args.token_stdin and not args.repository:
            install_parser.error("--token-stdin needs --repository.")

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

    # An author checks a manifest file with no configured install. Only --step needs one.
    if args.command == "check" and args.artifact == "manifest":
        from pathlib import Path

        from .app_server.install.packages import PackageRecord
        from .apps import loader
        from .manifests.check import check_manifests
        from .manifests.exceptions import ManifestError

        installation = Path(args.installation) if args.installation else None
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
            settings = druks.settings.load_settings()
            druks.settings.configure_settings(settings)
            if settings.manifests_dir.is_dir():
                installation = settings.manifests_dir
        paths = [Path(file) for file in args.files]
        # A file names the services and the events of the apps and the services that the
        # installation enables, as the start reads them.
        loader.register_enabled_apps(druks.settings.list_disabled_apps())
        loader.register_enabled_services(druks.settings.list_enabled_services())
        loader.discover_apps()
        try:
            manifests = check_manifests(
                paths,
                installation=installation,
                lint=not args.no_lint,
                package_folders=PackageRecord.read(installation.parent).list_folders()
                if installation
                else (),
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
            # Only the app server has the code of some apps, and the step can need none of them.
            errors = {} if settings.app_server_image else None
            loader.load_installed_apps(checked=manifests, errors=errors)
            for name, error in (errors or {}).items():
                print(f"The app {name} does not load here: {error}", file=sys.stderr)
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

    values = {}
    if args.command == "apps" and (token := os.environ.get("DRUKS_APP_SERVER_TOKEN")):
        from .app_server.install.startup import fetch_secrets

        try:
            values = asyncio.run(fetch_secrets(token))
        except DruksError as error:
            raise SystemExit(f"druks apps serve: {error}") from error
    settings = druks.settings.load_settings(**values)
    druks.settings.configure_settings(settings)
    druks.settings.setup_logging(settings)
    druks.settings.ensure_data_dirs(settings)

    if args.command == "apps" and args.action == "install":
        import httpx

        from .app_server.install.secrets import get_install_token

        # The install changes the running web, so web runs it. The command is on the
        # machine of web, or in its container.
        url = f"http://127.0.0.1:{os.environ.get('DRUKS_WEB_PORT', '8001')}"
        try:
            answer = httpx.post(
                f"{url}/api/app-server/install",
                headers={"Authorization": f"Bearer {get_install_token(settings)}"},
                json={
                    "confirm": args.confirm,
                    "repository": args.repository,
                    "commit": args.commit,
                    "token": sys.stdin.read().strip() if args.token_stdin else "",
                    "remove": args.remove,
                },
                # An app server can take a minute and a half to start, and minutes to build a
                # package.
                timeout=600,
            )
        except httpx.TransportError as error:
            raise SystemExit(
                f"druks apps install: Druks does not answer at {url}: {error}. Start Druks, "
                "then run the command again."
            ) from error
        if answer.is_success:
            print(json.dumps(answer.json(), indent=2))
            return
        if answer.status_code == 422:
            raise SystemExit(f"druks apps install: {answer.json()['detail']}")
        raise SystemExit(
            f"druks apps install: Druks answered {answer.status_code}. Read its log for the "
            "error: docker compose logs web"
        )

    # The app server loads its apps when core sends the manifest files.
    if args.command == "apps":
        if not settings.app_server_secret:
            raise SystemExit(
                "druks apps serve: DRUKS_APP_SERVER_SECRET is not set. Set it to the secret "
                "that signs the messages between core and the app server."
            )
        import uvicorn

        from .app_server.app import add_call_to_log_line, create_server

        for handler in logging.getLogger().handlers:
            handler.addFilter(add_call_to_log_line)
        # setup_logging() configured the log, so uvicorn configures none.
        uvicorn.run(create_server(args.release), host=args.host, port=args.port, log_config=None)
        return

    from .apps.loader import load_installed_apps

    # The code of the other apps can be only in the app server. A developer has no app server.
    has_app_server = bool(settings.app_server_image) and args.command != "makemigrations"
    load_installed_apps(has_app_server=has_app_server)

    if args.command == "init-db":
        run_migrations(
            settings.database_url.get_secret_value(),
            settings.apps_database_url.get_secret_value(),
        )
        return

    if args.command == "makemigrations":
        make_app_migration(args.app, args.message, settings.database_url.get_secret_value())
        return

    if args.command == "usage":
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
        from .browser.sessions import BrowserSession
        from .chat.bridge import Bridge
        from .registry import iter_apps
        from .sandbox.templates import prepare_sandbox_templates

        if has_app_server:
            from .app_server.exceptions import AppServerDownError
            from .app_server.install.connection import declare_app_server_apps

            try:
                declare_app_server_apps(settings)
            except AppServerDownError as error:
                print(
                    f"druks sandboxes: the app server does not answer: {error}. For the "
                    "sandboxes of its apps, run this command again when it does.",
                    file=sys.stderr,
                )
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
