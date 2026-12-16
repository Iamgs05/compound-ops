from datetime import datetime, timezone

import pytest

from compoundops.executor.fake import FakeExecutor
from compoundops.safety.policy import SafetyMode
from compoundops.workflow.verify import run
from test_workflows import make_ctx


@pytest.mark.parametrize("line,expected", [
    ("2020/01/01 10:00:00 [error] upstream refused", "READY"),
    ("W20200101 10:00:00.123456 123 fatal", "READY"),
    ("2020-01-01 10:00:00,123 ERROR client", "READY"),
    ("2020-01-01T10:00:00.123456789Z Error decoding", "READY"),
    ("[Error] no timestamp", "DEGRADED"),
    ("2020/99/01 10:00:00 error", "DEGRADED"),
    ("2099-01-01T00:00:00Z critical", "DEGRADED"),
])
def test_window_preserves_evidence(tmp_project, healthy_disk, line, expected):
    ex = FakeExecutor(script=healthy_disk, policy=lambda c: (0, f"{line}\n{line}") if c.startswith("tail") else 0)
    ctx = make_ctx(tmp_project, "verify", SafetyMode.read, executor=ex)
    logs = ctx.manifest.services["api"].logs
    logs.window_seconds = 3600
    logs.utc_offset_minutes = 480
    result = run(ctx).payload
    assert result["status"] == expected
    assert len(result["log_history"] or result["log_findings"]) == 1
    if expected == "READY":
        assert result["log_history"][0]["lines"] == [line]
    else:
        assert result["log_findings"][0]["time_uncertain"]


def test_recent_and_old_in_one_channel(tmp_project, healthy_disk):
    now = datetime.now(timezone.utc).isoformat()
    stream = f"2020-01-01T00:00:00Z error old\n{now} error new"
    ex = FakeExecutor(script=healthy_disk, policy=lambda c: (0, stream) if c.startswith("tail") else 0)
    ctx = make_ctx(tmp_project, "verify", SafetyMode.read, executor=ex)
    ctx.manifest.services["api"].logs.window_seconds = 60
    result = run(ctx).payload
    assert result["status"] == "DEGRADED"
    assert result["log_findings"][0]["lines"] == [f"{now} error new"]
    assert len(result["log_history"]) == 1


def test_window_config_is_validated(tmp_project):
    from compoundops.manifest.loader import ManifestError, load_manifest

    path = tmp_project / ".ops/project-ops.yaml"
    source = path.read_text().replace("logs:\n", "logs:\n      window_seconds: 60\n      utc_offset_minutes: 480\n")
    path.write_text(source)
    logs = load_manifest(tmp_project).services["api"].logs
    assert (logs.window_seconds, logs.utc_offset_minutes) == (60, 480)
    path.write_text(source.replace("window_seconds: 60", "window_seconds: true"))
    with pytest.raises(ManifestError):
        load_manifest(tmp_project)


@pytest.mark.parametrize("boundary,wanted", [
    ("", "READY"), ("==> other.log <==\n", "DEGRADED"),
    ("--- stderr ---\n", "DEGRADED"), ("unrelated\n", "DEGRADED"),
])
def test_java_continuation_stays_with_its_record(tmp_project, healthy_disk, boundary, wanted):
    stream = f"2020-01-01T00:00:00Z WARN old connection\n{boundary}java.io.IOException: closed"
    ex = FakeExecutor(script=healthy_disk, policy=lambda c: (0, stream) if c.startswith("tail") else 0)
    ctx = make_ctx(tmp_project, "verify", SafetyMode.read, executor=ex)
    ctx.manifest.services["api"].logs.window_seconds = 60
    assert run(ctx).payload["status"] == wanted
