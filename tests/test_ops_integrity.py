import json
from datetime import datetime

import pytest
import yaml

from compoundops.executor.factory import make_run_executor
from compoundops.executor.fake import FakeExecutor
from compoundops.health.checker import check_health
from compoundops.manifest.loader import load_manifest
from compoundops.run import query
from compoundops.safety.policy import SafetyMode
from test_runs_multi import _project, _seed
from test_ssh_executor import _fake_result
from test_workflows import make_ctx


def test_recursive_rollup(tmp_path):
    for parent, run in [("one", "run-a"), ("two", "run-b"), ("copy", "run-b"),
                        ("examples", "run-example"), ("Backups", "run-old")]:
        path = _project(tmp_path / parent, "same")
        _seed(path / ".ops/runs", run)
    (path / ".ops/runs/run-broken").mkdir()
    data = query.recursive_report(tmp_path, days=7, now=datetime.now().astimezone())
    assert data["global"]["totals"]["total"] == 2
    assert len(data["projects"]) == 3
    assert sum(r["duplicates"] for r in data["projects"]) == 1
    assert data["examples"]["global"]["totals"]["total"] == 1
    assert data["archives"]["global"]["totals"]["total"] == 1
    assert data["archives"]["projects"][0]["unreadable"] == 1


def test_shallow_collision(tmp_path):
    for name in ("one", "two"):
        path = _project(tmp_path, name)
        (path / ".ops/project-ops.yaml").write_text("project: {name: same}")
        _seed(path / ".ops/runs", "run-" + name)
    assert len(query.discover_project_runs(tmp_path)) == 2


@pytest.mark.parametrize("mode,reason,expected", [
    (SafetyMode.read, "Connection timed out during banner exchange", 2),
    (SafetyMode.apply, "Connection timed out during banner exchange", 1),
    (SafetyMode.read, "Host key verification failed", 1),
    (SafetyMode.read, "Permission denied", 1),
    (SafetyMode.read, "remote command exited", 1),
])
def test_retry_only_read_transient(tmp_project, monkeypatch, mode, reason, expected):
    import compoundops.executor.ssh as ssh
    ctx = make_ctx(tmp_project, "health", mode)
    ctx.manifest.environments["test"].retries = 1
    calls = []
    monkeypatch.setattr(ssh, "run_process", lambda *a, **kw: calls.append(1) or
                        _fake_result("uname -a", "failed", 255, stderr=reason))
    ex = make_run_executor(ctx.manifest, "test", mode, ctx.recorder)
    assert not ex.run("uname -a").ok
    assert len(calls) == expected


def test_partial_transport(tmp_project):
    class Mixed(FakeExecutor):
        def run(self, command, **kwargs):
            if "8000" in command:
                return _fake_result(command, "error", 255, stderr="Connection refused")
            return super().run(command, **kwargs)
    m = load_manifest(tmp_project)
    report = check_health(m, "dev", Mixed())
    assert report.overall == "FAILED"
    assert report.to_dict()["collection"] == "partial"
    assert report.service("api").checks[0].name == "transport"
    down = check_health(m, "dev", FakeExecutor(policy=lambda c: 7 if "8000" in c else 0))
    assert down.service("api").checks[0].name == "http"


def test_safe_evidence_and_interrupted_write(tmp_project, monkeypatch):
    rec = make_ctx(tmp_project, "diagnose", SafetyMode.read).recorder
    path = rec.add_yaml_evidence("diagnose-bundle.yaml", {"x": "token: hidden", "z": "\x01"})
    assert "hidden" not in yaml.safe_load(path.read_text())["x"]
    assert json.loads(rec.add_json_evidence("health.json", {"x": "\x01"}).read_text())["x"] == "\x01"
    path.write_text("x: ***REDACTED***")
    item = query.load_runs(tmp_project)[0]
    assert "diagnose-bundle.yaml" in query.evidence_errors(item)[0]
    monkeypatch.setattr("os.replace", lambda *args: (_ for _ in ()).throw(OSError("interrupted")))
    with pytest.raises(OSError):
        rec._write_run_yaml()
    assert not query.load_runs(tmp_project)[0].unreadable


def test_transport_is_not_service_diagnosis(tmp_project):
    from compoundops.diagnose.collector import collect_evidence

    class Missing(FakeExecutor):
        def run(self, command, **kwargs):
            return _fake_result(command, "error", 255, stderr="ssh: connection refused")

    bundle = collect_evidence(load_manifest(tmp_project), "dev", Missing())
    assert any("transport" in msg for msg in bundle.failing_signals)
    assert not any("unhealthy" in msg or "unreachable" in msg for msg in bundle.failing_signals)
