"""Tests for the evidence-driven diagnose collector and workflow."""

from pathlib import Path

import pytest
import yaml

from compoundops.diagnose.collector import collect_evidence
from compoundops.executor.fake import FakeExecutor
from compoundops.executor.guarded import GuardedExecutor
from compoundops.experience.store import ExperienceStore
from compoundops.manifest.loader import load_manifest
from compoundops.models.run import RunStatus
from compoundops.safety.policy import SafetyMode
from compoundops.workflow.diagnose import run as run_diagnose

from conftest import VALID_MANIFEST
from test_workflows import make_ctx


def seed_deploy_run(tmp_project: Path, status: str = "failed") -> None:
    run_dir = tmp_project / ".ops" / "runs" / "run-20260919-030000-seed"
    run_dir.mkdir(parents=True)
    (run_dir / "run.yaml").write_text(
        f"id: run-20260919-030000-seed\nproject: demo-app\nenvironment: dev\n"
        f"task: deploy\nmode: apply\ngit_commit: null\n"
        f"started_at: '2026-09-19T03:00:00+08:00'\n"
        f"finished_at: '2026-09-19T03:02:00+08:00'\nstatus: {status}\nsteps: []\n"
        f"recalled_experiences: []\nproblems: [deploy failed]\n"
        f"resolution: ''\nartifacts: []\n"
    )


def seed_experience(tmp_project: Path, status: str = "candidate") -> None:
    d = tmp_project / ".ops" / "knowledge" / "experiences"
    d.mkdir(parents=True, exist_ok=True)
    (d / "EXP-0001.md").write_text(
        "---\nid: EXP-0001\ntitle: api down after bad config\ntask: diagnose\n"
        "components: [api]\nenvironments: [dev]\n"
        "symptoms: [api down, connection refused]\ntags: []\nseverity: high\n"
        "root_cause: bad yaml in config\nresolution: restore config\n"
        "verification: []\nprevention: [validate config]\npreflight_checks: []\n"
        f"status: {status}\ncreated: 2026-09-19\nupdated: 2026-09-19\n"
        + ("verified_at: 2026-09-19\n" if status == "verified" else "")
        + "---\n\nlesson body"
    )


class TestCollector:
    def test_bundle_has_failing_service_and_details(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: 1 if "8000" in c else 0)
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", ex,
                                  symptom="api down")
        api = next(s for s in bundle.to_dict()["services"] if s["name"] == "api")
        assert api["status"] == "FAILED"

    def test_log_tail_included(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: (0, "ERROR connection refused")
                          if c.startswith("tail") else 0)
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", ex)
        api = next(s for s in bundle.to_dict()["services"] if s["name"] == "api")
        assert api["logs"]
        assert "connection refused" in api["logs"][0]["tail"]

    def test_recent_deploy_runs_listed(self, tmp_project):
        seed_deploy_run(tmp_project)
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        assert any(r["id"] == "run-20260919-030000-seed"
                   and r["task"] == "deploy" and r["status"] == "failed"
                   for r in bundle.to_dict()["recent_runs"])

    def test_recalled_experiences_with_trust(self, tmp_project):
        seed_experience(tmp_project, status="candidate")
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor(),
                                  symptom="api down")
        recalled = bundle.to_dict()["recalled"]
        assert any(r["id"] == "EXP-0001" and r["trust"] == "candidate" for r in recalled)

    def test_report_shows_full_df_not_just_header(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: (0,
            "Filesystem      Size  Used Avail Use% Mounted on\n"
            "/dev/sda1       100G   95G  5G   95% /")
            if c == "df -h ." else 0)
        from compoundops.diagnose.collector import collect_evidence, render_report
        bundle = collect_evidence(load_manifest(tmp_project), "dev", ex)
        report = render_report(bundle)
        assert "/dev/sda1" in report  # data line, not just the header

    def test_recent_failed_run_is_a_failing_signal(self, tmp_project):
        seed_deploy_run(tmp_project, status="failed")
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        assert any("run-20260919-030000-seed" in s for s in bundle.failing_signals)

    def test_recent_timeout_run_is_a_failing_signal(self, tmp_project):
        run_dir = tmp_project / ".ops" / "runs" / "run-20260919-040000-timeout"
        run_dir.mkdir(parents=True)
        (run_dir / "run.yaml").write_text(
            "id: run-20260919-040000-timeout\nproject: demo-app\nenvironment: dev\n"
            "task: deploy\nmode: apply\ngit_commit: null\n"
            "started_at: '2026-09-19T04:00:00+08:00'\n"
            "finished_at: '2026-09-19T04:05:00+08:00'\nstatus: timeout\nsteps: []\n"
            "recalled_experiences: []\nproblems: [deploy command timed out]\n"
            "resolution: ''\nartifacts: []\n"
        )
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        assert any("run-20260919-040000-timeout" in s for s in bundle.failing_signals)

    def test_transient_symptom_hint_when_all_healthy(self, tmp_project):
        from compoundops.diagnose.collector import collect_evidence, render_report
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor(),
                                  symptom="container restarts")
        report = render_report(bundle)
        assert "transient" in report

    def test_log_command_channel_collected(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n")
        ex = FakeExecutor(policy=lambda c: (0, "Error: [Errno 13] Permission denied")
                          if c.startswith("docker logs") else 0)
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_path), "dev", ex)
        web = bundle.to_dict()["services"][0]
        assert web["logs"] and web["logs"][0]["command"] == "docker logs --tail 50 web"
        assert "Permission denied" in web["logs"][0]["tail"]

    def test_report_renders_command_channel_logs(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n")
        ex = FakeExecutor(policy=lambda c: (0, "Error: boom")
                          if c.startswith("docker logs") else 0)
        from compoundops.diagnose.collector import collect_evidence, render_report
        bundle = collect_evidence(load_manifest(tmp_path), "dev", ex)
        report = render_report(bundle)
        assert "docker logs --tail 50 web" in report

    def test_log_command_reads_stderr_on_success(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n")
        ex = FakeExecutor(script={
            "docker logs --tail 50 web": (0, "", "Traceback: boom")})
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_path), "dev", ex)
        assert "Traceback: boom" in bundle.to_dict()["services"][0]["logs"][0]["tail"]

    def test_blocked_log_command_surfaces_reason(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n")
        ex = FakeExecutor(script={
            "docker logs --tail 50 web": (2, "", "blocked by READ-mode classification")})
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_path), "dev", ex)
        tail = bundle.to_dict()["services"][0]["logs"][0]["tail"]
        assert tail == "(no output: blocked by READ-mode classification)"

    def test_declared_facts_appended(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services: {}\n"
            "diagnose:\n  facts:\n"
            "    - name: containers\n      command: docker ps -a\n"
            "    - name: web-restarts\n"
            "      command: docker inspect -f '{{.RestartCount}}' web\n")
        ex = FakeExecutor(policy=lambda c: (0, "web   Up 2 hours") if "ps -a" in c
                          else (0, "7"))
        from compoundops.diagnose.collector import collect_evidence, render_report
        bundle = collect_evidence(load_manifest(tmp_path), "dev", ex)
        facts = bundle.to_dict()["facts"]
        assert "web   Up 2 hours" in facts["containers"]
        assert facts["web-restarts"] == "7"
        assert "os" in facts  # built-ins still present
        assert "containers" in render_report(bundle)

    def test_declared_fact_failure_recorded_not_raised(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services: {}\n"
            "diagnose:\n  facts:\n    - name: containers\n      command: docker ps -a\n")
        ex = FakeExecutor(policy=lambda c: 1 if "ps -a" in c else 0)
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_path), "dev", ex)
        assert bundle.to_dict()["facts"]["containers"] == "(command failed: exit=1)"

    def test_signal_verb_matches_run_status(self, tmp_project):
        for suffix, status in (("050000-timeout", "timeout"),
                               ("050100-errored", "error"),
                               ("050200-ok", "successful"),
                               ("050300-blocked", "blocked")):
            run_dir = tmp_project / ".ops" / "runs" / f"run-20260919-{suffix}"
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "run.yaml").write_text(
                f"id: run-20260919-{suffix}\nproject: demo-app\nenvironment: dev\n"
                f"task: deploy\nmode: apply\ngit_commit: null\n"
                f"started_at: '2026-09-19T05:00:00+08:00'\n"
                f"finished_at: '2026-09-19T05:01:00+08:00'\nstatus: {status}\n"
                f"steps: []\nrecalled_experiences: []\nproblems: []\n"
                f"resolution: ''\nartifacts: []\n")
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        signals = " | ".join(bundle.failing_signals)
        assert "run-20260919-050000-timeout timed out" in signals
        assert "run-20260919-050100-errored errored" in signals
        assert "050200-ok" not in signals and "050300-blocked" not in signals

    def test_empty_fact_renders_placeholder(self, tmp_project):
        from compoundops.diagnose.collector import collect_evidence, render_report
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        bundle.facts["empty"] = ""
        assert "? empty" in render_report(bundle)

    def test_recent_custom_task_runs_listed(self, tmp_project):
        run_dir = tmp_project / ".ops" / "runs" / "run-20260919-060000-build"
        run_dir.mkdir(parents=True)
        (run_dir / "run.yaml").write_text(
            "id: run-20260919-060000-build\nproject: demo-app\nenvironment: dev\n"
            "task: build-index\nmode: apply\ngit_commit: null\n"
            "started_at: '2026-09-19T06:00:00+08:00'\n"
            "finished_at: '2026-09-19T06:20:00+08:00'\nstatus: failed\nsteps: []\n"
            "recalled_experiences: []\nproblems: [index build failed]\n"
            "resolution: ''\nartifacts: []\n")
        from compoundops.diagnose.collector import collect_evidence
        bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        # fixture manifest declares no tasks: a build-index run is not surfaced
        assert not any("build-index" in str(r.get("id")) for r in bundle.recent_runs)

        ops = tmp_project / ".ops"
        (ops / "project-ops.yaml").write_text(
            (ops / "project-ops.yaml").read_text()
            + "tasks:\n  build-index: {command: sh scripts/build.sh}\n")
        bundle2 = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
        assert any(r.get("task") == "build-index" for r in bundle2.recent_runs)


class TestWorkflow:
    def test_failing_signal_exit_1_with_evidence(self, tmp_project):
        seed_deploy_run(tmp_project)
        seed_experience(tmp_project)
        ex = FakeExecutor(policy=lambda c: 1 if "8000" in c else 0)
        ctx = make_ctx(tmp_project, "diagnose", SafetyMode.read, executor=ex,
                       service="api", symptom="api down")
        result = run_diagnose(ctx)
        assert result.exit_code == 1
        assert result.status is RunStatus.successful  # collection succeeded
        assert result.payload["services"][0]["status"] == "FAILED"
        evidence = ctx.recorder.run_dir / "evidence"
        assert (evidence / "diagnose-bundle.yaml").exists()
        report = (evidence / "diagnose-report.md").read_text()
        assert "api down" in report
        assert "EXP-0001" in report
        data = yaml.safe_load((ctx.recorder.run_dir / "run.yaml").read_text())
        step_names = [s["name"] for s in data["steps"]]
        assert "recall" in step_names and "evidence" in step_names
        assert "EXP-0001" in data["recalled_experiences"]

    def test_healthy_environment_exit_0(self, tmp_project):
        ctx = make_ctx(tmp_project, "diagnose", SafetyMode.read,
                       service="api", symptom="looks fine")
        result = run_diagnose(ctx)
        assert result.exit_code == 0

    def test_service_scopes_probes(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "diagnose", SafetyMode.read, executor=ex,
                       service="api", symptom="x")
        run_diagnose(ctx)
        # vector-search pgrep pattern not probed when scoped to api
        assert not any("vector_search" in c.command for c in ex.calls)

    def test_no_service_probes_all(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "diagnose", SafetyMode.read, executor=ex, symptom="x")
        run_diagnose(ctx)
        probed = {c.command for c in ex.calls}
        assert any("8000" in cmd for cmd in probed)       # api http probe
        assert any("vector_search" in cmd for cmd in probed)


class TestOsAwareMemoryFacts:
    def test_linux_bundle_skips_vm_stat(self, tmp_project):
        from compoundops.diagnose.collector import collect_evidence

        m = load_manifest(tmp_project)
        ex = FakeExecutor(script={
            "uname -a": (0, "Linux srv 5.15.0-91 x86_64\n"),
            "free -m": (0, "MEM-OUT\n"),
            "vm_stat": (1, "", "sh: vm_stat: command not found"),
        })
        bundle = collect_evidence(m, "dev", ex)
        assert bundle.facts["memory"].startswith("MEM-OUT")
        assert "vm_stat" not in [c.command for c in ex.calls]


class TestLocalProbeCwdIssue19:
    """diagnose facts and log tails resolve relative paths
    against the project-dir when the executor carries it as workdir."""

    MANIFEST = """\
project:
  name: cwd-demo

environments:
  lab:
    type: local

services:
  s3:
    type: process
    health:
      type: command
      command: cat probe-marker.txt
    logs:
      paths: [rel-service.log]

dependencies:
  - name: db
    check: cat dep-marker.txt

diagnose:
  facts:
    - name: labfact
      command: cat fact-marker.txt
"""

    def test_facts_and_log_tails_resolve_in_project_dir(
            self, tmp_path, monkeypatch):
        from compoundops.diagnose.collector import collect_evidence
        from compoundops.executor.local import LocalExecutor

        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(self.MANIFEST)
        (tmp_path / "probe-marker.txt").write_text("probe-ok")
        (tmp_path / "dep-marker.txt").write_text("dep-ok")
        (tmp_path / "fact-marker.txt").write_text("fact-ok")
        (tmp_path / "rel-service.log").write_text("ERROR line one\n")
        outside = tmp_path.parent / "issue19-outside-diag"
        outside.mkdir(exist_ok=True)
        monkeypatch.chdir(outside)

        manifest = load_manifest(tmp_path)
        bundle = collect_evidence(manifest, "lab",
                                  LocalExecutor(workdir=str(tmp_path)))
        assert bundle.facts["labfact"] == "fact-ok"
        assert bundle.dependencies[0]["status"] == "PASS"
        logs = bundle.services[0]["logs"]
        assert logs and "ERROR line one" in logs[0]["tail"]


class TestFactFailureVisibility:
    FACT_MANIFEST = VALID_MANIFEST.replace(
        "read_only_commands: [bin/status.sh]",
        "read_only_commands: [bin/status.sh, .venv/bin/python]",
    ) + """
diagnose:
  facts:
    - name: buildinfo
      command: .venv/bin/python -c "import re; print(re.search('a;b', 'ab'))"
    - name: blockedfact
      command: cat VERSION; cat BUILD
"""

    @pytest.fixture
    def fact_project(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(self.FACT_MANIFEST)
        return tmp_path

    @staticmethod
    def _guarded():
        return GuardedExecutor(
            FakeExecutor(), SafetyMode.read,
            extra_allowed=["bin/status.sh", ".venv/bin/python"])

    def test_quoted_semicolon_fact_now_collects(self, fact_project):
        bundle = collect_evidence(load_manifest(fact_project), "dev",
                                  self._guarded())
        assert bundle.facts_failed == ["blockedfact"]  # only the real violation
        assert "command failed" not in bundle.facts["buildinfo"]

    def test_guard_blocked_fact_is_a_failing_signal(self, fact_project):
        bundle = collect_evidence(load_manifest(fact_project), "dev",
                                  self._guarded())
        assert bundle.facts_failed == ["blockedfact"]
        assert "fact blockedfact failed to run" in bundle.failing_signals
        assert bundle.facts["blockedfact"].startswith("(command failed:")
        d = bundle.to_dict()
        assert d["facts_failed"] == ["blockedfact"]


class TestDiagnoseScopeFiltering:
    @pytest.fixture
    def scoped_project(self, tmp_path):
        from test_manifest import SCOPED_MANIFEST, write_manifest
        return write_manifest(tmp_path, SCOPED_MANIFEST)

    def test_out_of_scope_services_not_probed(self, scoped_project):
        ex = FakeExecutor()
        bundle = collect_evidence(load_manifest(scoped_project), "site-b", ex)
        probed = {s["name"] for s in bundle.services}
        assert probed == {"ingest", "shared-api"}
        assert {s["name"] for s in bundle.services_skipped} == {"web", "extract"}

    def test_report_lists_out_of_scope_section(self, scoped_project):
        from compoundops.diagnose.collector import render_report
        bundle = collect_evidence(load_manifest(scoped_project), "site-b",
                                  FakeExecutor())
        text = render_report(bundle)
        assert "Out-of-scope services" in text
        assert "host role 'web' not present in environment 'site-b'" in text

    def test_explicit_out_of_scope_service_is_config_error(self, scoped_project):
        ctx = make_ctx(scoped_project, "diagnose", SafetyMode.read,
                       env_name="site-b", service="web")
        result = run_diagnose(ctx)
        assert result.status == RunStatus.error and result.exit_code == 3
        assert "not in scope" in result.human_text()


def test_recent_runs_filter_env_before_limit(tmp_project):
    from test_runs_query import write_run

    runs = tmp_project / ".ops/runs"
    write_run(runs, "run-dev", environment="dev",
              finished_at="2026-01-01T00:00:00+00:00")
    for i, env in enumerate(("test", "test", "test", None)):
        write_run(runs, f"run-other-{i}", environment=env, status="failed",
                  finished_at="2026-01-02T00:00:00+00:00")

    bundle = collect_evidence(load_manifest(tmp_project), "dev", FakeExecutor())
    assert [r["id"] for r in bundle.recent_runs] == ["run-dev"]
    assert not bundle.failing_signals


@pytest.mark.parametrize("output", ["", "partial log"])
def test_log_timeout_retains_status_and_partial_output(tmp_project, output):
    from compoundops.models.execution import ExecStatus

    class TimeoutExecutor(FakeExecutor):
        def run(self, command, **kwargs):
            result = super().run(command, **kwargs)
            if command.startswith("tail "):
                result.status = ExecStatus.timeout
                result.exit_code = None
                result.stdout = output
            return result

    bundle = collect_evidence(load_manifest(tmp_project), "dev", TimeoutExecutor())
    log = bundle.services[0]["logs"][0]
    assert log["available"] is False
    assert "timeout" in log["tail"] and "exit=None" not in log["tail"]
    assert output in log["tail"]
