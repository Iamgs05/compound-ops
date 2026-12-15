"""CLI integration tests for the diagnose workflow (real local execution)."""

import json
from pathlib import Path

from test_cli import run_cli


def diagnose_project(tmp_path: Path) -> Path:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "api.log").write_text(
        "2026-09-19 INFO started\n"
        "2026-09-19 ERROR connection refused while binding port\n"
        "2026-09-19 FATAL exiting\n"
    )
    ops = tmp_path / ".ops"
    ops.mkdir()
    (ops / "project-ops.yaml").write_text(
        "project: {name: diag-demo}\n"
        "environments:\n"
        "  dev: {type: local}\n"
        "services:\n"
        "  api:\n"
        "    type: process\n"
        "    health: {type: command, command: 'exit 1'}\n"
        "    logs: {paths: [logs/api.log]}\n"
        "  worker:\n"
        "    type: process\n"
        "    health: {type: command, command: 'true'}\n"
        "dependencies:\n"
        "  - {name: mysql, check: 'true'}\n"
    )
    return tmp_path


class TestDiagnoseCLI:
    def test_failing_service_exit_1_with_report(self, tmp_path):
        project = diagnose_project(tmp_path)
        proc = run_cli(["diagnose", "--env", "dev", "--service", "api",
                        "--symptom", "api is down", "--json"], project)
        assert proc.returncode == 1
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False  # severity contract: failing signals found
        data = payload["data"]
        assert data["services"][0]["status"] == "FAILED"
        assert "api is down" in data["symptom"]
        report = Path(data["report"])
        assert report.exists()
        content = report.read_text()
        assert "api is down" in content
        assert "ERROR connection refused" in content  # log tail as evidence
        assert "Hypothesis workspace" in content

    def test_healthy_service_exit_0(self, tmp_path):
        project = diagnose_project(tmp_path)
        proc = run_cli(["diagnose", "--env", "dev", "--service", "worker", "--json"], project)
        assert proc.returncode == 0
        payload = json.loads(proc.stdout)
        assert payload["data"]["services"][0]["status"] == "READY"

    def test_no_service_probes_all(self, tmp_path):
        project = diagnose_project(tmp_path)
        proc = run_cli(["diagnose", "--env", "dev", "--json"], project)
        payload = json.loads(proc.stdout)
        names = {s["name"] for s in payload["data"]["services"]}
        assert names == {"api", "worker"}

    def test_unknown_service_config_error(self, tmp_path):
        project = diagnose_project(tmp_path)
        proc = run_cli(["diagnose", "--env", "dev", "--service", "ghost", "--json"], project)
        assert proc.returncode == 3

    def test_human_output(self, tmp_path):
        project = diagnose_project(tmp_path)
        proc = run_cli(["diagnose", "--env", "dev", "--service", "api"], project)
        assert "failing signal" in proc.stdout
        assert "report:" in proc.stdout

    def test_learn_after_diagnose_closes_loop(self, tmp_path):
        project = diagnose_project(tmp_path)
        proc = run_cli(["diagnose", "--env", "dev", "--service", "api", "--json"], project)
        assert proc.returncode == 1
        proc = run_cli(["learn", "--json"], project)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["data"]["status"] == "candidate"
        exp_file = Path(payload["data"]["path"])
        assert "api is down" in exp_file.read_text() or "FAILED" in exp_file.read_text()


def test_diagnose_survives_unreadable_history(tmp_path):
    from test_runs_query import write_run

    project = diagnose_project(tmp_path)
    runs = project / ".ops/runs"
    write_run(runs, "run-valid", environment="dev")
    write_run(runs, "run-malformed", environment="dev", problems=1)
    for name, content in (
        ("run-list", b"- invalid"),
        ("run-binary", b"\xff"),
        ("run-invalid-date", b"finished_at: 2026-13-02T00:00:00Z"),
    ):
        (write_run(runs, name) / "run.yaml").write_bytes(content)

    proc = run_cli(["diagnose", "--service", "worker", "--json"], project)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert [r["id"] for r in payload["data"]["recent_runs"]] == ["run-valid"]
    assert Path(payload["data"]["report"]).exists()
    assert (Path(payload["run"]) / "summary.md").exists()
    assert (Path(payload["run"]) / "status").read_text().strip() == "successful"


def test_other_env_failure_does_not_change_exit_code(tmp_path):
    from test_runs_query import write_run

    project = diagnose_project(tmp_path)
    runs = project / ".ops/runs"
    for env, expected in (("test", 0), ("dev", 1)):
        write_run(runs, f"run-{env}", environment=env, status="failed")
        proc = run_cli(["diagnose", "--env", "dev", "--service", "worker", "--json"], project)
        assert proc.returncode == expected, proc.stderr
        data = json.loads(proc.stdout)["data"]
        report = Path(data["report"]).read_text()
        assert "run-test" not in report and "run-test" not in proc.stdout
        assert ("run-dev" in report) == bool(expected)
        assert len(data["failing_signals"]) == expected


def test_missing_log_is_a_collection_signal(tmp_path):
    project = diagnose_project(tmp_path)
    manifest = project / ".ops/project-ops.yaml"
    manifest.write_text(manifest.read_text().replace("exit 1", "true"))
    log = project / "logs/api.log"
    log.unlink()
    for content in (None, "", "ERROR old entry"):
        if content is not None:
            log.write_text(content)
        proc = run_cli(["diagnose", "--service", "api", "--json"], project)
        assert proc.returncode == (1 if content is None else 0), proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["status"] == "successful"
        data = payload["data"]
        assert Path(data["bundle"]).exists()
        assert data["services"][0]["status"] == "READY"
        assert data["services"][0]["logs"][0]["available"] is (content is not None)
        expected = ["service api log channel 1 unavailable"] if content is None else []
        assert data["failing_signals"] == expected
