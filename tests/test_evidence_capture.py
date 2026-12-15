"""Evidence capture must not splice or drop output in the middle.

Two failures, one root cause — in-place elision:
  1. diagnose facts (`docker ps -a`) lost the middle rows, so container
     evidence vanished exactly when a diagnosis needed it;
  2. action output evidence (`<task>-output.txt`) got a newline marker
     spliced mid-string, turning JSON output unparseable.

Expected now: evidence files keep the FULL output (bounded by a large cap
with a trailing note only — never a mid-text splice); long diagnose facts
and log tails keep a head preview in the bundle plus a pointer to the full
output's evidence file.
"""

import json
from pathlib import Path

import pytest

from compoundops.executor.fake import FakeExecutor
from compoundops.manifest.loader import load_manifest
from compoundops.models.execution import CommandResult, ExecStatus
from compoundops.run.recorder import RunRecorder
from compoundops.safety.policy import SafetyMode
from compoundops.workflow.base import record_action_output
from compoundops.workflow.deploy import _collect_service_logs
from compoundops.workflow.diagnose import run as run_diagnose

from test_workflows import make_ctx


def _result(stdout: str = "", stderr: str = "") -> CommandResult:
    return CommandResult(
        command="bin/status.sh", argv=None, host="local",
        status=ExecStatus.successful, exit_code=0,
        stdout=stdout, stderr=stderr,
        started_at="2026-10-21T08:00:00+00:00",
        finished_at="2026-10-21T08:00:01+00:00", duration_s=1.0,
    )


def _recorder(tmp_project: Path) -> RunRecorder:
    manifest = load_manifest(tmp_project)
    return RunRecorder.create(
        root=tmp_project, project=manifest.project.name,
        environment="dev", task="test", mode="read",
    )


def _fact_project(tmp_path: Path) -> Path:
    ops = tmp_path / ".ops"
    ops.mkdir(exist_ok=True)
    (ops / "project-ops.yaml").write_text(
        "project: {name: d}\nenvironments: {dev: {type: local}}\n"
        "services: {}\n"
        "diagnose:\n  facts:\n    - name: containers\n      command: docker ps -a\n")
    return tmp_path


def _docker_ps_table(ports: range) -> str:
    header = "CONTAINER ID   IMAGE                                    STATUS        PORTS\n"
    rows = [f"9f3c{p % 100:02d}a71b2c3  registry.local/reid/vector-svc-{p}"
            f"        Up 3 hours    0.0.0.0:{p}->8000/tcp" for p in ports]
    return header + "\n".join(rows) + "\n"


class TestActionOutputEvidence:
    def test_long_json_output_stays_parseable(self, tmp_project):
        """`run status` case: >16 KiB JSON must survive byte-for-byte."""
        recorder = _recorder(tmp_project)
        payload = json.dumps({"services": [
            {"name": f"svc-{i}", "port": 18000 + i, "state": "running"}
            for i in range(600)]})
        assert len(payload) > 16_000
        name = record_action_output(recorder, "status", _result(stdout=payload))
        raw = (recorder.run_dir / "evidence" / name).read_text()
        assert json.loads(raw) == json.loads(payload)

    def test_oversize_output_capped_at_end_not_middle(self, tmp_project):
        """Beyond the 1 MiB evidence cap: head kept, note appended at the
        end — never a mid-text splice."""
        recorder = _recorder(tmp_project)
        huge = "x" * (1_048_576 + 5_000)
        name = record_action_output(recorder, "status", _result(stdout=huge))
        raw = (recorder.run_dir / "evidence" / name).read_text()
        assert raw.startswith("x" * 100_000)
        assert "<elided" not in raw
        assert "<evidence capped" in raw
        assert raw.rstrip().endswith("limit)>")


class TestDiagnoseFacts:
    def test_long_fact_full_output_saved_with_pointer(self, tmp_path):
        """`docker ps -a` case: middle containers must be recoverable."""
        project = _fact_project(tmp_path)
        table = _docker_ps_table(range(18060, 18090))
        assert len(table) > 2_000 and "18080" in table and "18082" in table
        ex = FakeExecutor(policy=lambda c: (0, table) if "ps -a" in c else 0)
        ctx = make_ctx(project, "diagnose", SafetyMode.read,
                       executor=ex, symptom="svc down")
        result = run_diagnose(ctx)

        fact = result.payload["facts"]["containers"]
        full_path = ctx.recorder.run_dir / "evidence" / "facts" / "containers.txt"
        assert full_path.exists(), "full-output evidence file missing"
        full = full_path.read_text()
        assert full == table, "evidence file must hold the complete output"
        assert "18080" in full and "18082" in full
        assert "evidence/facts/containers.txt" in fact  # pointer in place
        assert fact.startswith("CONTAINER ID")          # head preview kept

    def test_pointer_visible_in_report_even_past_20_lines(self, tmp_path):
        project = _fact_project(tmp_path)
        table = _docker_ps_table(range(18000, 18060))  # ~60 lines
        ex = FakeExecutor(policy=lambda c: (0, table) if "ps -a" in c else 0)
        ctx = make_ctx(project, "diagnose", SafetyMode.read,
                       executor=ex, symptom="svc down")
        result = run_diagnose(ctx)
        report = Path(result.payload["report"]).read_text()
        assert "evidence/facts/containers.txt" in report

    def test_short_fact_unchanged_no_evidence_file(self, tmp_path):
        project = _fact_project(tmp_path)
        table = _docker_ps_table(range(18000, 18003))
        assert len(table) <= 2_000
        ex = FakeExecutor(policy=lambda c: (0, table) if "ps -a" in c else 0)
        ctx = make_ctx(project, "diagnose", SafetyMode.read,
                       executor=ex, symptom="svc down")
        result = run_diagnose(ctx)
        assert result.payload["facts"]["containers"] == table
        assert not (ctx.recorder.run_dir / "evidence" / "facts").exists()


class TestDiagnoseLogTails:
    def _log_project(self, tmp_path: Path) -> Path:
        ops = tmp_path / ".ops"
        ops.mkdir(exist_ok=True)
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 200 web\n")
        return tmp_path

    @pytest.mark.parametrize("code", [0, 1])
    @pytest.mark.parametrize("channel", ["command", "path"])
    def test_both_log_streams_survive(self, tmp_path, tmp_project, code, channel):
        project = self._log_project(tmp_path) if channel == "command" else tmp_project
        cmd = "docker logs --tail 200 web" if channel == "command" else "tail -n 50 logs/api.log"
        ex = FakeExecutor(script={cmd: (code, "app up", "ERROR stream-2")})
        ctx = make_ctx(project, "diagnose", SafetyMode.read, executor=ex)
        result = run_diagnose(ctx)
        names = _collect_service_logs(ctx)
        for text in (result.payload["services"][0]["logs"][0]["tail"],
                     (ctx.recorder.run_dir / "evidence" / names[0]).read_text()):
            assert "app up\n--- stderr ---\nERROR stream-2" in text

    def test_long_mixed_log_has_full_evidence(self, tmp_path):
        project = self._log_project(tmp_path)
        marker = "private-demo-value"
        ex = FakeExecutor(script={"docker logs --tail 200 web":
                                  (0, "app up", marker + "x" * 4100 + "end of stderr")})
        ctx = make_ctx(project, "diagnose", SafetyMode.read, executor=ex)
        ctx.recorder.secret_values = [marker]
        result = run_diagnose(ctx)
        tail = result.payload["services"][0]["logs"][0]["tail"]
        assert "evidence/logs/web-1.txt" in tail
        full = (ctx.recorder.run_dir / "evidence/logs/web-1.txt").read_text()
        assert full.endswith("end of stderr")
        for text in (full, json.dumps(result.payload), Path(result.payload["bundle"]).read_text(),
                     Path(result.payload["report"]).read_text()):
            assert marker not in text and "REDACTED" in text

    def test_long_log_tail_full_output_saved_with_pointer(self, tmp_path):
        project = self._log_project(tmp_path)
        body = "\n".join(
            f"2026-10-21T07:{m:02d}Z lvl=info vector-svc component=embed "
            f"batch={m} status=ok latency_ms={m * 7}" for m in range(120))
        assert len(body) > 4_000
        marker_line = "2026-10-21T07:59Z lvl=error vector-svc CRASH mid-loop"
        output = body[:len(body) // 2] + "\n" + marker_line + "\n" + body[len(body) // 2:]
        ex = FakeExecutor(policy=lambda c: (0, output) if "docker logs" in c else 0)
        ctx = make_ctx(project, "diagnose", SafetyMode.read,
                       executor=ex, symptom="crash")
        result = run_diagnose(ctx)
        entry = result.payload["services"][0]["logs"][0]
        full_dir = ctx.recorder.run_dir / "evidence" / "logs"
        files = list(full_dir.glob("web-*.txt")) if full_dir.exists() else []
        assert files, "full-output log evidence file missing"
        full = files[0].read_text()
        assert full == output
        assert marker_line in full
        assert str(files[0].relative_to(ctx.recorder.run_dir)) in entry["tail"]


class TestDeployServiceLogs:
    def test_service_log_evidence_not_elided(self, tmp_project):
        body = "\n".join(f"2026-10-21 line {i} of api log" for i in range(700))
        assert len(body) > 16_000
        ex = FakeExecutor(script={"tail -n 50 logs/api.log": (0, body)})
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.read, executor=ex)
        names = _collect_service_logs(ctx)
        assert names == ["service-api-logs.txt"]
        raw = (ctx.recorder.run_dir / "evidence" / names[0]).read_text()
        assert f"line {650} of api log" in raw  # mid-text rows survive
        assert "<elided" not in raw


class TestDeployLogScopeFiltering:
    def test_deploy_log_capture_skips_out_of_scope_services(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: scopedlogs}\n"
            "environments:\n"
            "  east: {type: local}\n"
            "  west: {type: local}\n"
            "services:\n"
            "  east-api:\n"
            "    type: process\n"
            "    environments: [east]\n"
            "    logs: {paths: [logs/east-api.log]}\n"
            "dependencies: []\n"
            "test: {command: ./t.sh}\n"
            "deploy: {command: ./d.sh}\n"
            "rollback: {command: ./r.sh}\n")
        ex = FakeExecutor(script={"tail -n 50 logs/east-api.log": (0, "ERROR x")})
        ctx = make_ctx(tmp_path, "deploy", SafetyMode.read,
                       env_name="west", executor=ex)
        assert _collect_service_logs(ctx) == []


@pytest.mark.parametrize("stdout,stderr", [("out", ""), ("", "err"), ("", "")])
def test_log_output_preserves_single_or_empty_streams(stdout, stderr):
    from compoundops.workflow.base import log_output
    assert log_output(_result(stdout, stderr)) == stdout + stderr
