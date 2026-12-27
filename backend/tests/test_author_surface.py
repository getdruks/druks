import importlib
import subprocess
import sys

import druks
import pytest

# The documented v1 app-author surface: each concern namespace and the
# exact names it exports. Pattern A — no root facade; druks stays thin.
AUTHOR_SURFACE = {
    "druks.apps": {"App", "AppSettings", "Choices", "Secret"},
    "druks.browser": {
        "BrowserClient",
        "BrowserCommandError",
        "BrowserSession",
        "BrowserSessionSignedOutError",
        "BrowserSessionStatus",
    },
    "druks.services": {
        "Connection",
        "OauthClient",
        "OauthExchangeError",
        "OauthRefreshError",
        "Resource",
        "ResourceError",
        "Service",
        "ServiceConnectError",
        "ServiceNotConnectedError",
        "ServiceStoppedError",
        "auth",
    },
    "druks.sandbox": {"Sandbox", "SandboxMcpServer", "SandboxSecret"},
    "druks.chat": {"Bot", "BotUser"},
    "druks.workflows": {
        "AgentCall",
        "AgentCallResponse",
        "AgentCallStatus",
        "FatalError",
        "Gate",
        "GateTimeout",
        "Instruction",
        "Journal",
        "OperatorReply",
        "RunResponse",
        "Subject",
        "SubjectStatus",
        "SubjectSummary",
        "WaitFailed",
        "WaitTimeout",
        "Workflow",
        "WorkflowError",
        "WorkflowEvent",
        "YesNo",
        "step",
        "task",
    },
    "druks.db": {"Model", "StoredSubject", "atomic", "db_session"},
    "druks.db.fields": {"EncryptedJsonField", "EncryptedTextField", "Secret", "SecretsMapping"},
    "druks.schemas": {"InstructionOutput", "Schema"},
    "druks.ui": {
        "Action",
        "Block",
        "Calendar",
        "Callout",
        "Card",
        "Cards",
        "Chart",
        "ChartSeries",
        "CheckboxField",
        "Columns",
        "ControlsValue",
        "DateTimeField",
        "Divider",
        "EmptyState",
        "Fact",
        "Facts",
        "Field",
        "FileSummary",
        "Files",
        "Follows",
        "Form",
        "GateControls",
        "Image",
        "ImageGallery",
        "Link",
        "List",
        "Markdown",
        "Menu",
        "Metric",
        "Metrics",
        "MultiSelectField",
        "MultiUploadField",
        "NumberField",
        "NumberValue",
        "Option",
        "Page",
        "Progress",
        "ProgressStep",
        "Quote",
        "RadioField",
        "RowsField",
        "SecretField",
        "Section",
        "SelectField",
        "Stack",
        "StatusValue",
        "SubjectActivity",
        "SubjectStatus",
        "Table",
        "TableColumn",
        "TableRow",
        "Text",
        "TextAreaField",
        "TextField",
        "TextValue",
        "TimeValue",
        "Timeline",
        "TimelineItem",
        "UploadField",
        "Value",
        "Video",
        "page",
    },
    "druks.signals": {"subscribe"},
    "druks.events": {"Event"},
    "druks.files": {"File", "FileField"},
    "druks.prompts": {"render_prompt"},
}


@pytest.mark.parametrize("module_name, exports", AUTHOR_SURFACE.items())
def test_namespace_matches_author_surface(module_name, exports):
    module = importlib.import_module(module_name)
    assert set(module.__all__) == exports
    for name in exports:
        assert getattr(module, name) is not None


def test_root_druks_stays_thin():
    # druks is a service, not a library — the root exports only its version; the
    # author API lives in the concern namespaces above.

    assert druks.__all__ == ["__version__"]


def test_importing_the_apps_namespace_loads_no_models():
    # Every layer imports druks.apps, the models among them. A model that
    # druks.apps loaded would close an import cycle.
    result = subprocess.run(
        [sys.executable, "-c", "import sys, druks.apps; print('druks.models' in sys.modules)"],
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "False", result.stderr
