"""Validate the Mintlify site and the manifests in its examples."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from markdown_it import MarkdownIt
from markdown_it.token import Token

DOCS = Path("docs")
MARKDOWN = MarkdownIt()
MINT = ["npx", "--yes", "--prefer-offline", "mint@4.3.206"]


def check_examples(pages: dict[Path, list[Token]]) -> None:
    with TemporaryDirectory() as folder:
        examples = []
        for page, blocks in pages.items():
            for block in blocks:
                if block.type != "fence" or not block.map or block.info == "yaml template":
                    continue
                lines = block.content.splitlines()
                if any(line.startswith(("apiVersion:", "kind:")) for line in lines):
                    language = block.info.partition(" ")[0]
                    suffix = "md" if language in ("md", "markdown") else "yaml"
                    example = Path(f"{page}.line-{block.map[0] + 1}.{suffix}")
                    target = Path(folder) / example
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(block.content)
                    examples.append(example)
        if examples:
            subprocess.run(["druks", "check", "manifest", *examples], cwd=folder, check=True)


def main() -> None:
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "docs"],
        text=True,
    )
    pages = {
        page: MARKDOWN.parse(page.read_text())
        for page in sorted(map(Path, files.split("\0")))
        if page.suffix in (".md", ".mdx") and page.is_file()
    }
    check_examples(pages)
    subprocess.run([*MINT, "validate"], cwd=DOCS, check=True)
    subprocess.run(
        [*MINT, "broken-links", "--check-anchors", "--check-redirects"], cwd=DOCS, check=True
    )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
