"""pyproject version and package __version__ must stay in sync."""
import re
from pathlib import Path

import pytest

import compoundops

REPO = Path(__file__).resolve().parents[1]


def test_version_sync():
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version = "(.+)"$', pyproject, flags=re.M)
    assert m, "pyproject version line missing"
    assert m.group(1) == compoundops.__version__


def test_cli_version_flag(capsys):
    from compoundops.cli.main import main

    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert compoundops.__version__ in capsys.readouterr().out


def test_chinese_manual_declares_the_package_version():
    """#18: the cover, chapter 1 and chapter 2 each state the release the
    manual describes, and a missed edit used to pass every check."""
    manual = (REPO / "docs" / "manual-zh.md").read_text(encoding="utf-8")
    section = "cover"
    missing = {"cover", "chapter 1", "chapter 2"}
    errors = []
    for number, line in enumerate(manual.splitlines(), start=1):
        heading = re.match(r"^## (\d+)\. ", line)
        if heading:
            section = f"chapter {heading.group(1)}"
        for version in re.findall(r"本手册对应.*?\*\*v([^*]+)\*\*", line):
            missing.discard(section)
            if version != compoundops.__version__:
                errors.append(
                    f"manual-zh.md:{number} declares v{version}, expected v{compoundops.__version__}"
                )

    if missing:
        errors.append(f"missing version declaration in {', '.join(sorted(missing))}")
    assert not errors, "\n".join(errors)
