"""The catalog of an image: the read of `docker run --rm <image> catalog`, then the judge.

The build process reads the catalog of the image it built and stores the document in the
version row; the observer reads a catalog the same way until B20.5. The law of what counts as
a valid catalog is the contracts' `judge_catalog`; this module only runs the command and hands
the document over.
"""

from __future__ import annotations

import json

from telos_contracts.judge import Check, judge_catalog

from .docker import DockerError, DockerRuntime

CATALOG_KINDS = {"system": "system_catalog", "environment": "environment_catalog"}


class CatalogFailure(ValueError):
    """The image printed no catalog of its kind. `checks` are the judge's checks so far."""

    def __init__(self, message: str, checks: list[Check] | None = None) -> None:
        super().__init__(message)
        self.checks = list(checks or [])


def read_catalog(runtime: DockerRuntime, image: str, kind: str) -> tuple[dict, list[Check]]:
    """Run the catalog command of the image and judge the document as a catalog of `kind`.

    `kind` is `system` or `environment` (the schema name is taken too). Return the document
    and the judge's checks, every one passed. A command that fails, a document that is not
    JSON, or a failed check is a `CatalogFailure` that carries the checks so far.
    """
    kind = kind.removesuffix("_catalog")
    if kind not in CATALOG_KINDS:
        raise ValueError(f"unknown kind {kind!r}; the kinds are {', '.join(CATALOG_KINDS)}")
    try:
        out = runtime.run_once(image, ["catalog"])
    except DockerError as error:
        raise CatalogFailure(f"{image} catalog: {error}") from error
    try:
        document = json.loads(out)
    except ValueError:
        document = out  # The judge says it is not a JSON object.
    checks = judge_catalog(kind, document)
    for name, passed, detail in checks:
        if not passed:
            raise CatalogFailure(f"{image} catalog: {name}: {detail}", checks)
    return document, checks
