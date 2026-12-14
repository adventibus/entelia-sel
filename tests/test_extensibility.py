"""The extensibility check of production.md D. An independent developer's package
(``examples/acme-pdf``: PDF text extraction with PDFium, a native library) is written with the SDK
and the SEL library alone, built as a wheel, locked with hashes and installed in an environment of
its own (``scripts/artifacts.py add``). It is hosted by its own Worker and composed into an
authorized registry by the operator's definition. The General Agent, which is never told its name,
finds it by its manifest's description and uses it on a user's PDF. Nothing in Entelia or SEL
names it, and every other Worker knows it by its metadata only."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fixtures.pdf import document

ALICE = "tok-alice"
REPO = Path(__file__).resolve().parent.parent
PAGES = ["Quarterly report", "Revenue grew (12%) in Q3"]


def add_docs(doc: dict) -> None:
    """The operator's change: the service ``docs`` of type ``acme.pdf`` in Root, granted to
    sessions. The definition says nothing of what it does: that comes from its package."""
    doc["services"]["docs"] = {"type": "acme.pdf", "init": {}, "description": {"kind": "pdf"}}
    sessions = doc["services"]["sessions"]["init"]
    sessions["grants"]["docs"] = "$grant:docs"
    sessions["services"].append({"name": "docs", "kind": "shared", "grant": "docs"})
    sessions["descriptions"]["docs"] = {"kind": "pdf"}


@pytest.mark.artifacts
@pytest.mark.definition(add_docs, {"model": "pdf"})
def test_an_independent_package_is_installed_hosted_composed_discovered_and_used(deployment):
    d = deployment
    assert "acme-pdf" in d.pools and d.pools["acme-pdf"] == ["acme/pdf"], d.pools
    (d.dir / "ws" / "users" / "alice" / "report.pdf").write_bytes(document(PAGES))
    sid = d.session(ALICE)
    status, body = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": "t1", "text": "read /users/alice/report.pdf"})
    assert status == 202, body
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert text == "docs__text: 2 pages: " + " / ".join(PAGES), text
    [x] = [x for _, t, x, _ in d.states() if t == "acme.pdf"]  # one executor, created from the descriptor
    # only acme's Worker has its code; the others know it by its manifest and descriptor (catalog)
    py = d.envs / "control" / "bin" / "python"
    probe = "import entelia.packages as p\ntry:\n    p.program('acme.pdf')\nexcept p.PackageError as e:\n    print(e)"
    out = subprocess.run([str(py), "-I", "-c", probe], env=d.worker_env("control"), capture_output=True, text=True, check=True)
    assert "only the metadata of acme/pdf" in out.stdout, out.stdout
    # nothing in Entelia's SDK or SEL names it
    named = subprocess.run(["grep", "-rIl", "-e", "acme.pdf", "-e", "acme_pdf", "-e", "acme/pdf",
                            str(REPO / "packages"), str(REPO / "std"), str(REPO / "definitions"),
                            str(REPO.parent / "entelia" / "sdk" / "python" / "src")], capture_output=True, text=True)
    assert named.stdout == "", named.stdout


@pytest.mark.artifacts
@pytest.mark.definition(add_docs, {"model": "pdf"})
def test_a_file_that_is_not_a_pdf_is_refused_by_the_package(deployment):
    d = deployment
    (d.dir / "ws" / "users" / "alice" / "report.pdf").write_bytes(b"plain text, not a PDF")
    sid = d.session(ALICE)
    d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": "t1", "text": "read /users/alice/report.pdf"})
    assert d.done(ALICE, sid, "t1")["result"]["ok"]["text"] == "refused: {'refused': 'not_a_pdf'}"


def test_a_pdf_whose_pages_do_not_load_is_refused_not_raised():
    """Found by the reference deployment: a model's garbled base64 decoded to a PDF that opens but
    whose page does not load; the program raised, the Worker retried it without end, and every
    caller of the executor waited. It is answered not_a_pdf (in the package's own environment)."""
    import os
    import subprocess
    import sys
    env = os.environ.get("ENTELIA_ARTIFACTS")
    if not env:
        pytest.skip("needs ENTELIA_ARTIFACTS (the package's environment: pypdfium2)")
    code = (
        "import sys, base64; sys.path.insert(0, sys.argv[1])\n"
        "from fixtures.pdf import document\n"
        "from acme_pdf import Pdf\n"
        "raw = document(['one', 'two']).replace(b'/Kids [3 0 R', b'/Kids [9 0 R', 1)\n"
        "job = {'req': {'op': 'text', 'data': base64.b64encode(raw).decode()}}\n"
        "print(Pdf().invoke(None, job))\n")
    py = os.path.join(env, "envs", "acme-pdf", "bin", "python")
    out = subprocess.run([py, "-c", code, os.path.dirname(__file__)], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "{'refused': 'not_a_pdf'}", out.stderr
