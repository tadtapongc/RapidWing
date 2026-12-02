"""Architecture boundary tests: enforce the import rules in CLAUDE.md with the ``ast`` import graph.

Modelled on RapidFOAM's ``tests/test_architecture.py``. Rules:

1. **Layers.** ``schema`` < ``geometry`` < ``cad`` < ``cfd`` < ``optimize`` < ``web`` / ``cli``.
   A package never imports a higher layer, lazily or not.
2. **Cluster-safe geometry.** ``schema``, ``geometry`` and ``cad`` run on old CentOS 7 cluster
   nodes: they never import RapidFOAM, torch/BoTorch, Optuna, gmsh or the web stack. The one
   exception is the optional SolidWorks exporter, which may import ``build123d`` inside functions.
3. **One RapidFOAM boundary.** Only ``cfd/`` imports ``rapidfoam``.
4. **Optional extras stay optional.** ``.[bo]``, ``.[hpc]``, ``.[step]`` and ``.[2d]`` packages are
   never imported at module level, so the core works without them.
5. **Web stack stays in ``web/``.** FastAPI, pydantic and uvicorn are imported only there.

Imports under ``if TYPE_CHECKING:`` have no runtime effect and are ignored. Pre-existing
violations are listed in ``KNOWN_DEBT`` with the reason; a new violation is a hard failure, and a
debt entry that no longer occurs must be deleted.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "rapidwing"

LAYER = {"schema": 0, "geometry": 1, "cad": 2, "cfd": 3, "optimize": 4, "web": 5, "cli": 5}
CLUSTER_SAFE = {"schema", "geometry", "cad"}
OPTIONAL_EXTRAS = {"torch", "botorch", "gpytorch", "optuna", "gmsh", "build123d"}
WEB_STACK = {"fastapi", "pydantic", "uvicorn", "starlette"}
CLUSTER_FORBIDDEN = {"rapidfoam", "paramiko"} | OPTIONAL_EXTRAS | WEB_STACK

# (module, rule, imported top-level package or rapidwing layer) -> reason it is tolerated.
KNOWN_DEBT: dict[tuple[str, str, str], str] = {
    ("rapidwing.cfd.screen_2d", "layer", "optimize"):
        "2D pre-screen reuses DesignSpaceCodec/SobolProposer; move them below cfd to fix",
    ("rapidwing.optimize.store", "rapidfoam", "rapidfoam"):
        "provenance hash reads RapidFOAM's git SHA from its install path",
    ("rapidwing.cli", "rapidfoam", "rapidfoam"):
        "SSH runner reuses RapidFOAM's ClusterSSHClient",
    ("rapidwing.web.state", "rapidfoam", "rapidfoam"):
        "Studio reuses RapidFOAM's ClusterSSHClient and saved cluster config",
    ("rapidwing.web.routers.runs", "rapidfoam", "rapidfoam"):
        "trial inspector parses force/residual logs with RapidFOAM's postproc readers",
}


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(SRC.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _layer(module: str) -> str | None:
    parts = module.split(".")
    if parts[0] != "rapidwing" or len(parts) < 2:
        return None
    return parts[1] if parts[1] in LAYER else None


def _is_type_checking_block(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _imports(tree: ast.Module) -> list[tuple[str, bool]]:
    """Return ``(imported module, at_module_level)`` for every runtime import."""
    out: list[tuple[str, bool]] = []

    def visit(node: ast.AST, in_function: bool) -> None:
        if _is_type_checking_block(node):
            for child in node.orelse:  # only the else branch runs
                visit(child, in_function)
            return
        if isinstance(node, ast.Import):
            out.extend((alias.name, not in_function) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.append((node.module, not in_function))
        nested = in_function or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        for child in ast.iter_child_nodes(node):
            visit(child, nested)

    visit(tree, False)
    return out


def _violations() -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        module = _module_name(path)
        layer = _layer(module)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for imported, module_level in _imports(tree):
            top = imported.split(".")[0]
            target_layer = _layer(imported)

            if layer and target_layer and LAYER[target_layer] > LAYER[layer]:
                found.add((module, "layer", target_layer))

            if layer in CLUSTER_SAFE and top in CLUSTER_FORBIDDEN:
                lazy_step_export = (
                    module == "rapidwing.cad.step_exporter" and top == "build123d" and not module_level
                )
                if not lazy_step_export:
                    found.add((module, "cluster-safe", top))

            if top == "rapidfoam" and layer != "cfd" and layer not in CLUSTER_SAFE:
                found.add((module, "rapidfoam", top))

            if top in OPTIONAL_EXTRAS and module_level:
                found.add((module, "optional-extra", top))

            if top in WEB_STACK and layer != "web" and layer not in CLUSTER_SAFE:
                found.add((module, "web-stack", top))
    return found


def test_no_new_boundary_violations() -> None:
    new = sorted(v for v in _violations() if v not in KNOWN_DEBT)
    assert not new, "import boundary violations (see tests/test_architecture.py docstring):\n" + "\n".join(
        f"  {m} [{rule}] -> {target}" for m, rule, target in new
    )


def test_known_debt_is_not_stale() -> None:
    stale = sorted(set(KNOWN_DEBT) - _violations())
    assert not stale, "fixed debt still listed in KNOWN_DEBT, delete it:\n" + "\n".join(
        f"  {m} [{rule}] -> {target}" for m, rule, target in stale
    )


@pytest.mark.parametrize(
    "source, expected",
    [
        ("import torch\n", [("torch", True)]),
        ("def f():\n    import optuna\n", [("optuna", False)]),
        ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from rapidwing.cfd import x\n",
         [("typing", True)]),
        ("class A:\n    def m(self):\n        from rapidfoam.core import y\n", [("rapidfoam.core", False)]),
        ("from . import sibling\n", []),
    ],
)
def test_import_scanner(source: str, expected: list[tuple[str, bool]]) -> None:
    assert _imports(ast.parse(source)) == expected
