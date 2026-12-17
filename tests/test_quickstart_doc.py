"""The quickstarts' runnable commands must work — doc-rot guard.

Extracts ```bash fenced blocks from docs/quickstart.md and
docs/quickstart-zh.md (the two must stay in step) and executes the
runnable ones (blocks that install, clone, touch the user's real skill setup,
or carry a `# skip-in-doc-test` marker are skipped) inside a scratch copy of
the repo's example project — in one shell, in document order, with nothing
set up beforehand.

The scratch is what a fresh clone gives a reader: the example's `state/`,
`logs/`, `.ops/runs/` and `.ops/knowledge/` are gitignored and absent.
Provisioning alone leaves the services stopped, so each quickstart has to
start the simulation itself, and its health step must report all three
services READY from the documented commands alone (#26).
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import doc_test_env

REPO = Path(__file__).resolve().parents[1]
DOCS = ["quickstart.md", "quickstart-zh.md"]
SKIP_MARKERS = ("pip install", "git+", "clone", "skill-install", "# skip-in-doc-test")
MARK = "### doc-test-block"
SERVICE_STATE = re.compile(r"^\s+[\w.-]+: (READY|DEGRADED|FAILED)\b", flags=re.M)


def runnable_blocks(doc: str) -> list[str]:
    text = (REPO / "docs" / doc).read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(.*?)```", text, flags=re.S)
    kept = [b for b in blocks if not any(m in b for m in SKIP_MARKERS)]
    assert kept, "no runnable blocks found — doc/test convention drifted"
    return kept


def run_as_pasted(blocks: list[str], cwd: Path, env: dict[str, str]) -> tuple:
    """Run the blocks the way a reader pastes them: one shell, in order.

    Returns the completed process and, keyed by block index, what each block
    printed on stdout.
    """
    script = "set -e\n" + "\n".join(
        f"echo '{MARK}{i}'\n{block}" for i, block in enumerate(blocks))
    result = subprocess.run(["/bin/sh", "-c", script], cwd=cwd, env=env,
                            capture_output=True, text=True, timeout=300)
    printed = {}
    for part in result.stdout.split(MARK)[1:]:
        number, _, output = part.partition("\n")
        if number.isdigit():
            printed[int(number)] = output
    return result, printed


@pytest.mark.parametrize("doc", DOCS)
def test_quickstart_commands_run_clean(tmp_path, doc):
    work = tmp_path / doc.removesuffix(".md")
    shutil.copytree(REPO / "examples" / "image-search", work / "examples" / "image-search")
    # strip local run history / experiences / simulated state so the demo
    # behaves as on a fresh clone (state/ and logs/ are gitignored)
    for stale in ("runs", "knowledge"):
        shutil.rmtree(work / "examples" / "image-search" / ".ops" / stale, ignore_errors=True)
    for stale in ("state", "logs"):
        shutil.rmtree(work / "examples" / "image-search" / stale, ignore_errors=True)

    env = doc_test_env(REPO, tmp_path)
    blocks = runnable_blocks(doc)
    result, printed = run_as_pasted(blocks, work, env)
    assert result.returncode == 0, (
        f"{doc}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    # From the documented setup alone, the health step must find all three
    # services READY. `health` exits 0 for DEGRADED too, so the exit status
    # alone would let a degraded walkthrough pass.
    health = [i for i, block in enumerate(blocks) if "health --env test" in block]
    assert len(health) == 1, "each quickstart should health-check the example once"
    states = SERVICE_STATE.findall(printed[health[0]])
    assert states == ["READY"] * 3, printed[health[0]]
