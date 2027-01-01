import subprocess
from pathlib import Path

import check_docs
import pytest


def test_invalid_examples_name_the_source_page_and_fence(capfd):
    page = Path("docs/build/example.md")
    blocks = check_docs.MARKDOWN.parse(
        """```yaml
steps: []
```

```yaml template
apiVersion: druks/v1
name: <service>
```

```yaml
apiVersion: druks/v1
kind: Workflow
name: broken
```

```markdown
---
apiVersion: druks/v1
kind: Agent
---
```
"""
    )
    with pytest.raises(subprocess.CalledProcessError):
        check_docs.check_examples({page: blocks})

    errors = capfd.readouterr().err
    assert "docs/build/example.md.line-10.yaml" in errors
    assert "docs/build/example.md.line-16.md" in errors
    assert "docs/build/example.md.line-5.yaml" not in errors
