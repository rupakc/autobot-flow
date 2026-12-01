"""Importing the package must not import any optional or heavy retrieval library."""

from __future__ import annotations

import subprocess
import sys

OPTIONAL = ("fastembed", "numpy", "onnxruntime", "torch", "sentence_transformers", "mcp")


def test_importing_the_package_imports_no_optional_library() -> None:
    code = (
        "import sys, autobot_flow, autobot_flow.app.workflow, autobot_flow.adapters.embeddings, "
        "autobot_flow.actions.knowledge, autobot_flow.retrieval.index;"
        f"bad = [m for m in {OPTIONAL!r} if m in sys.modules]; print(bad)"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.stdout.strip() == "[]", done.stderr


def test_a_default_run_never_imports_them_either(tmp_path: object) -> None:
    code = (
        "import sys, tempfile, pathlib;"
        "from autobot_flow.actions.knowledge import build_knowledge_tool;"
        "from autobot_flow.adapters.embeddings import create_embedder;"
        "from autobot_flow.spec.knowledge import EmbedderConfig, KnowledgeSource;"
        "create_embedder(EmbedderConfig(provider='hashing'));"
        "source = KnowledgeSource(name='a', path='b');"
        "build_knowledge_tool([source], pathlib.Path('.'), create_embedder);"
        f"print([m for m in {OPTIONAL!r} if m in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.stdout.strip() == "[]", done.stderr
