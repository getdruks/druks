from pathlib import Path
from typing import Annotated

import pydantic
import yaml

from . import schemas
from .exceptions import ManifestError

MANIFEST = pydantic.TypeAdapter(
    Annotated[
        schemas.App | schemas.Workflow | schemas.Step | schemas.Service | schemas.Watcher,
        pydantic.Field(discriminator="kind"),
    ]
)


class UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys of one mapping and says nothing, so the
    author loses the first one. This loader refuses the second key."""

    def construct_mapping(self, node, deep=False):
        keys = []
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in keys:
                raise yaml.constructor.ConstructorError(
                    problem=f"The key '{key}' is here twice. Keep one of them.",
                    problem_mark=key_node.start_mark,
                )
            keys.append(key)
        return super().construct_mapping(node, deep)


def check_manifests(paths: list[Path]) -> None:
    """Check the shape of each manifest file. The check reads every file before it
    raises, so one ``ManifestError`` holds every refusal of every file."""
    refusals = []
    for path in paths:
        try:
            MANIFEST.validate_python(yaml.load(path.read_text(), Loader=UniqueKeyLoader))
        except OSError as error:
            refusals.append(f"{path}: {error.strerror}")
        except yaml.YAMLError as error:
            refusals.append(f"{path}: {' '.join(str(error).split())}")
        except pydantic.ValidationError as error:
            for refusal in error.errors():
                # The first place of a refusal inside a file is its kind, which is
                # not a key of the file.
                key = ".".join(str(place) for place in refusal["loc"][1:])
                refusals.append(": ".join(filter(None, [str(path), key, refusal["msg"]])))
    if refusals:
        raise ManifestError("\n".join(refusals))
