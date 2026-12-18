"""Unit tests for compoundops.run.query (read-side of .ops/runs)."""

from datetime import datetime, timedelta
from pathlib import Path

import yaml

from compoundops.run.query import (
    RunSummary, execute_prune, load_runs, plan_prune, prune_plan_payload,
    read_run_yaml, render_show,
)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def days_ago(n: float) -> datetime:
    return datetime.now().astimezone() - timedelta(days=n)


def write_run(runs_dir: Path, run_id: str, **over) -> Path:
    """Handcraft a run dir — deterministic, no recorder needed."""
    data = {
        "id": run_id,
        "project": "demo",
        "environment": "test",
        "task": "deploy",
        "mode": "apply",
        "actor": "tester",
        "artifact_version": None,
        "git_commit": None,
        "started_at": iso(days_ago(1)),
        "finished_at": iso(days_ago(1) + timedelta(seconds=90)),
        "status": "successful",
        "steps": [],
        "recalled_experiences": [],
        "problems": [],
        "resolution": "",
        "artifacts": [],
    }
    data.update(over)
    d = runs_dir / run_id
    (d / "evidence").mkdir(parents=True, exist_ok=True)
    (d / "run.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))
    return d


class TestLoadRuns:
    def test_sorts_newest_first(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-a-old", started_at=iso(days_ago(5)),
                  finished_at=iso(days_ago(5)))
        write_run(runs_dir, "run-b-new", started_at=iso(days_ago(1)),
                  finished_at=iso(days_ago(1)))
        runs = load_runs(tmp_path)
        assert [r.id for r in runs] == ["run-b-new", "run-a-old"]

    def test_missing_runs_dir_returns_empty(self, tmp_path):
        assert load_runs(tmp_path) == []

    def test_marks_bad_yaml_unreadable(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        d = runs_dir / "run-x"
        d.mkdir(parents=True)
        (d / "run.yaml").write_text(":\n  - ][ not yaml")
        runs = load_runs(tmp_path)
        assert len(runs) == 1
        assert runs[0].unreadable is True
        assert runs[0].id == "run-x"

    def test_marks_non_dict_yaml_unreadable(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        d = runs_dir / "run-x"
        d.mkdir(parents=True)
        (d / "run.yaml").write_text("just a string")
        assert load_runs(tmp_path)[0].unreadable is True

    def test_marks_missing_run_yaml_unreadable(self, tmp_path):
        (tmp_path / ".ops" / "runs" / "run-x").mkdir(parents=True)
        assert load_runs(tmp_path)[0].unreadable is True

    def test_marks_bad_timestamp_unreadable(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-x", started_at="not-a-date")
        assert load_runs(tmp_path)[0].unreadable is True

    def test_skips_symlinked_run_dir(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        real = tmp_path / "elsewhere"
        real.mkdir()
        runs_dir.mkdir(parents=True)
        (runs_dir / "run-link").symlink_to(real)
        write_run(runs_dir, "run-real")
        assert [r.id for r in load_runs(tmp_path)] == ["run-real"]

    def test_ignores_non_run_dirs(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        (runs_dir / "notes").mkdir(parents=True)
        write_run(runs_dir, "run-x")
        assert [r.id for r in load_runs(tmp_path)] == ["run-x"]

    def test_duration_seconds(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-x",
                  started_at="2026-10-10T10:00:00+08:00",
                  finished_at="2026-10-10T10:01:32+08:00")
        assert load_runs(tmp_path)[0].duration_seconds == 92

    def test_non_utf8_run_yaml_unreadable(self, tmp_path):
        d = tmp_path / ".ops" / "runs" / "run-bin"
        d.mkdir(parents=True)
        (d / "run.yaml").write_bytes(b"\xff\xfe\x00bad")
        runs = load_runs(tmp_path)
        assert len(runs) == 1 and runs[0].unreadable is True

    def test_naive_timestamp_unreadable(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-x", started_at="2026-10-10T10:00:00")
        assert load_runs(tmp_path)[0].unreadable is True

    def test_load_maps_fields(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-1", artifact_version="v1.0.0",
                  problems=["boom"], recalled_experiences=["EXP-0009"],
                  artifacts=["a.txt", "b.txt"])
        d = runs_dir / "run-1"
        run = load_runs(tmp_path)[0]
        assert run.id == "run-1" and run.environment == "test"
        assert run.task == "deploy" and run.actor == "tester"
        assert run.artifact_version == "v1.0.0"
        assert run.problems == ["boom"]
        assert run.recalled == ["EXP-0009"]
        assert run.artifacts_count == 2
        assert run.unreadable is False
        assert run.dir == d


from compoundops.run.query import filter_runs, list_entry


class TestFilterRuns:
    def test_filters_by_all_four(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-1", task="deploy", environment="prod",
                  actor="alice", status="failed")
        write_run(runs_dir, "run-2", task="health", environment="prod",
                  actor="bob", status="successful")
        write_run(runs_dir, "run-3", task="deploy", environment="test",
                  actor="alice", status="successful")
        runs = load_runs(tmp_path)
        # load_runs returns newest-first (id-desc tiebreak for equal
        # started_at), so the deploy runs come back run-3 then run-1.
        assert [r.id for r in filter_runs(runs, task="deploy")] == \
            ["run-3", "run-1"]
        assert [r.id for r in filter_runs(runs, env="prod", status="failed")] \
            == ["run-1"]
        assert [r.id for r in filter_runs(runs, actor="bob")] == ["run-2"]
        assert filter_runs(runs, task="deploy", env="prod", status="failed",
                           actor="alice") and \
            filter_runs(runs, task="deploy", env="prod", status="successful",
                        actor="alice") == []

    def test_list_entry_shape(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-1", artifact_version="v1.2.3",
                  problems=["boom"], recalled_experiences=["EXP-0001"])
        entry = list_entry(load_runs(tmp_path)[0])
        assert entry == {
            "id": "run-1", "task": "deploy", "environment": "test",
            "mode": "apply", "actor": "tester", "status": "successful",
            "started_at": entry["started_at"],
            "finished_at": entry["finished_at"],
            "duration_seconds": 90, "artifact_version": "v1.2.3",
            "problems_count": 1, "recalled_count": 1,
            "unreadable": False, "dir": entry["dir"],
        }


from compoundops.run.query import build_report, render_report


class TestBuildReport:
    def _corpus(self, tmp_path):
        # Dirs must carry the run- prefix (load_runs/_is_run_dir contract);
        # the yaml `id` field preserves the ids used in the assertions below.
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-dep-ok", id="r-dep-ok", task="deploy",
                  status="successful",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)),
                  artifact_version="v1.1.0")
        write_run(runs_dir, "run-dep-bad", id="r-dep-bad", task="deploy",
                  status="failed",
                  started_at=iso(days_ago(2)), finished_at=iso(days_ago(2)),
                  artifact_version="v1.0.9",
                  problems=["preflight: EXP-0001 check failed (disk 91%)"])
        write_run(runs_dir, "run-dep-block", id="r-dep-block", task="deploy",
                  status="blocked",
                  started_at=iso(days_ago(3)), finished_at=iso(days_ago(3)),
                  recalled_experiences=["EXP-0001"])
        write_run(runs_dir, "run-health", id="r-health", task="health",
                  status="successful",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)))
        write_run(runs_dir, "run-running", id="r-running", task="deploy",
                  status="running",
                  finished_at=None, started_at=iso(days_ago(0.01)))
        write_run(runs_dir, "run-dep-nover", id="r-dep-nover", task="deploy",
                  status="successful",
                  started_at=iso(days_ago(4)), finished_at=iso(days_ago(4)))
        # far outside every default window
        write_run(runs_dir, "run-ancient", id="r-ancient", task="deploy",
                  status="failed",
                  started_at=iso(days_ago(30)), finished_at=iso(days_ago(30)))
        return load_runs(tmp_path)

    def test_totals_rate_and_by_task(self, tmp_path):
        runs = self._corpus(tmp_path)
        now = datetime.now().astimezone()
        window = [r for r in runs if r.started_at_dt >= now - timedelta(days=7)]
        data = build_report(window, runs, days=7, now=now)
        assert data["totals"] == {"total": 6, "successful": 3, "failed": 1,
                                  "blocked": 1, "timeout": 0, "error": 0,
                                  "running": 1}
        assert data["success_rate"] == round(3 / 6, 2)
        by_task = {row["task"]: row for row in data["by_task"]}
        assert by_task["deploy"]["total"] == 5
        assert by_task["deploy"]["successful"] == 2
        assert by_task["health"]["total"] == 1

    def test_deploy_timeline_only_versioned_asc(self, tmp_path):
        runs = self._corpus(tmp_path)
        now = datetime.now().astimezone()
        window = [r for r in runs if r.started_at_dt >= now - timedelta(days=7)]
        data = build_report(window, runs, days=7, now=now)
        ids = [row["id"] for row in data["deploy_timeline"]]
        assert ids == ["r-dep-bad", "r-dep-ok"]  # asc; nover/block excluded
        assert data["deploy_timeline"][0]["artifact_version"] == "v1.0.9"

    def test_failures_latest10_and_fallback(self, tmp_path):
        runs = self._corpus(tmp_path)
        now = datetime.now().astimezone()
        window = [r for r in runs if r.started_at_dt >= now - timedelta(days=7)]
        data = build_report(window, runs, days=7, now=now)
        failures = data["failures"]
        assert [f["id"] for f in failures] == ["r-dep-bad", "r-dep-block"]
        assert failures[0]["problem"].startswith("preflight: EXP-0001")
        assert failures[1]["problem"] == "(no problem recorded)"

    def test_failure_falls_back_to_resolution(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-res", task="deploy", status="failed",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)),
                  problems=[], resolution="health status DEGRADED")
        now = datetime.now().astimezone()
        data = build_report(load_runs(tmp_path), load_runs(tmp_path),
                            days=7, now=now)
        assert data["failures"][0]["problem"] == "health status DEGRADED"

    def test_blank_problem_falls_back_to_resolution(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-blank", task="deploy", status="failed",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)),
                  problems=[""],
                  resolution="Restarted the test service")
        now = datetime.now().astimezone()
        data = build_report(load_runs(tmp_path), load_runs(tmp_path),
                            days=7, now=now)
        assert data["failures"][0]["problem"] == (
            "Restarted the test service")
        text = render_report(data)
        assert "Restarted the test service" in text

    def test_whitespace_problem_skipped_for_next_problem(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-ws", task="deploy", status="failed",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)),
                  problems=["   ", "disk full"],
                  resolution="Restarted the test service")
        now = datetime.now().astimezone()
        data = build_report(load_runs(tmp_path), load_runs(tmp_path),
                            days=7, now=now)
        assert data["failures"][0]["problem"] == "disk full"
        assert "disk full" in render_report(data)

    def test_normal_problem_still_wins_over_resolution(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-norm", task="deploy", status="failed",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)),
                  problems=["health check failed"],
                  resolution="Restarted the test service")
        now = datetime.now().astimezone()
        data = build_report(load_runs(tmp_path), load_runs(tmp_path),
                            days=7, now=now)
        assert data["failures"][0]["problem"] == "health check failed"
        assert "health check failed" in render_report(data)

    def test_blank_problem_and_resolution_use_placeholder(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        write_run(runs_dir, "run-empty", task="deploy", status="failed",
                  started_at=iso(days_ago(1)), finished_at=iso(days_ago(1)),
                  problems=["", "  "], resolution="   ")
        now = datetime.now().astimezone()
        data = build_report(load_runs(tmp_path), load_runs(tmp_path),
                            days=7, now=now)
        assert data["failures"][0]["problem"] == "(no problem recorded)"
        assert "(no problem recorded)" in render_report(data)

    def test_experience_activity(self, tmp_path):
        runs = self._corpus(tmp_path)
        now = datetime.now().astimezone()
        window = [r for r in runs if r.started_at_dt >= now - timedelta(days=7)]
        data = build_report(window, runs, days=7, now=now)
        assert data["experience"]["runs_with_recall"] == 1
        assert data["experience"]["by_experience"] == [
            {"id": "EXP-0001", "times": 1}]

    def test_housekeeping_threshold_and_unreadable(self, tmp_path):
        runs = self._corpus(tmp_path)
        (tmp_path / ".ops" / "runs" / "run-junk").mkdir()
        runs = load_runs(tmp_path)
        now = datetime.now().astimezone()
        small = build_report([], runs, days=7, now=now)
        assert small["housekeeping"] == {
            "run_dirs_on_disk": len(runs), "unreadable": 1,
            "prune_hint": False}
        stuffed = [r for r in runs for _ in range(30)]  # fake 240 dirs
        big = build_report([], stuffed, days=7, now=now)
        assert big["housekeeping"]["prune_hint"] is True

    def test_render_report_headers(self, tmp_path):
        runs = self._corpus(tmp_path)
        now = datetime.now().astimezone()
        window = [r for r in runs if r.started_at_dt >= now - timedelta(days=7)]
        text = render_report(build_report(window, runs, days=7, now=now))
        assert text.startswith("# Runs report — last 7 days")
        assert "## By task" in text and "## Deploy timeline" in text
        assert "## Recent failures" in text
        assert "## Experience activity" in text
        assert "## Housekeeping" in text
        assert "recalled in 1 runs: EXP-0001 ×1" in text
        assert "1 blocked runs" in text


class TestPlanPrune:
    def _runs(self, tmp_path):
        # 时间偏移带余量（2.9/3.1 天），避免"恰好 N 天"落在断言边界上
        # 目录名必须 run-* 前缀（_is_run_dir 约束，Task 1）；yaml id 覆写保持断言字符串不变
        # run_id[2:] 去掉 "r-" 前缀 → 目录 run-d1，yaml id r-d1
        runs_dir = tmp_path / ".ops" / "runs"
        for run_id, n in (("r-d1", 1), ("r-d2", 2), ("r-d3", 2.9),
                          ("r-d4", 3.1), ("r-d5", 5)):
            write_run(runs_dir, f"run-{run_id[2:]}", id=run_id,
                      started_at=iso(days_ago(n)), finished_at=iso(days_ago(n)))
        write_run(runs_dir, "run-live", id="r-live", status="running",
                  finished_at=None, started_at=iso(days_ago(9)))
        junk = runs_dir / "run-junk"
        junk.mkdir(parents=True, exist_ok=True)
        (junk / "run.yaml").write_text("not: [valid, yaml")
        return load_runs(tmp_path)

    def test_keep_newest(self, tmp_path):
        runs = self._runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=2, now=now)
        # load_runs 倒序（最新在前）→ to_delete 保持倒序；渲染层负责正序展示
        assert [r.id for r in plan.to_delete] == ["r-d3", "r-d4", "r-d5"]

    def test_older_than_strict(self, tmp_path):
        runs = self._runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, older_than_days=3, now=now)
        deleted = {r.id for r in plan.to_delete}
        # 2.9 天前的 r-d3 不删（严格早于）；3.1/5 天前的删
        assert deleted == {"r-d4", "r-d5"}

    def test_criteria_intersection(self, tmp_path):
        runs = self._runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=4, older_than_days=2, now=now)
        assert [r.id for r in plan.to_delete] == ["r-d5"]

    def test_skips_running_and_unreadable(self, tmp_path):
        runs = self._runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=0, now=now)
        ids = {r.id for r in plan.to_delete}
        assert "r-live" not in ids and "run-junk" not in ids
        assert plan.skipped_running == ["r-live"]
        # unreadable 条目的 id 即目录名
        assert plan.skipped_unreadable == ["run-junk"]

    def test_execute_deletes_only_plan(self, tmp_path):
        runs = self._runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=1, now=now)
        deleted, failed = execute_prune(plan)
        assert failed == []
        assert set(deleted) == {r.id for r in plan.to_delete}
        for run in plan.to_delete:
            assert not run.dir.exists()
        # 保留的、running 的、unreadable 的都还在
        assert (tmp_path / ".ops" / "runs" / "run-d1").exists()
        assert (tmp_path / ".ops" / "runs" / "run-live").exists()
        assert (tmp_path / ".ops" / "runs" / "run-junk").exists()

    def test_payload_shape(self, tmp_path):
        runs = self._runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=100, now=now)
        payload = prune_plan_payload(plan)
        assert payload == {
            "criteria": {"keep": 100, "older_than_days": None},
            "would_delete_ids": [],  # keep=100 covers the whole corpus
            "skipped_running": ["r-live"],
            "skipped_unreadable": ["run-junk"],
        }


class TestQueryHardening:
    """corrupt/binary artifacts must never crash a read; prune
    survives undeletable dirs and reports them."""

    def test_render_show_survives_binary_summary_md(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        d = write_run(runs_dir, "run-x", task="deploy")
        (d / "summary.md").write_bytes(b"\xff\xfe\x00not-utf8")
        out = render_show(load_runs(tmp_path)[0])
        assert "run-x" in out
        assert "task: deploy" in out  # basic record rendered, no crash

    def test_render_show_survives_unreadable_summary_md(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        d = write_run(runs_dir, "run-x", task="deploy")
        summary = d / "summary.md"
        summary.write_text("# s\n")
        summary.chmod(0o000)
        try:
            out = render_show(load_runs(tmp_path)[0])
            assert "run-x" in out and "task: deploy" in out
        finally:
            summary.chmod(0o644)

    def test_read_run_yaml_binary_file_returns_none(self, tmp_path):
        runs_dir = tmp_path / ".ops" / "runs"
        d = write_run(runs_dir, "run-x")
        (d / "run.yaml").write_bytes(b"\xff\xfe\x00garbage")
        run = RunSummary(id="run-x", dir=d, unreadable=False)
        assert read_run_yaml(run) is None

    def test_execute_prune_reports_failures_and_continues(self, tmp_path,
                                                          monkeypatch):
        import shutil as _shutil
        runs_dir = tmp_path / ".ops" / "runs"
        for rid in ("run-a", "run-b", "run-c"):
            write_run(runs_dir, rid)
        runs = load_runs(tmp_path)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=0, now=now)
        real_rmtree = _shutil.rmtree

        def flaky_rmtree(path, *a, **kw):
            if "run-b" in str(path):
                raise PermissionError("nope")
            real_rmtree(path, *a, **kw)

        monkeypatch.setattr("compoundops.run.query.shutil.rmtree", flaky_rmtree)
        deleted, failed = execute_prune(plan)
        assert failed == ["run-b"]
        assert set(deleted) == {"run-a", "run-c"}
        assert (runs_dir / "run-b").exists()
        assert not (runs_dir / "run-a").exists()


def test_malformed_run_fields_are_unreadable(tmp_path):
    runs_dir = tmp_path / ".ops/runs"
    for field in ("problems", "recalled_experiences", "artifacts", "approvals"):
        for i, bad in enumerate((1, "ab", {})):
            write_run(runs_dir, f"run-{field}-{i}", **{field: bad})
    write_run(runs_dir, "run-naive", finished_at="2026-12-15T12:00:00")
    write_run(runs_dir, "run-valid", problems=None, approvals=None)
    readable = [r.id for r in load_runs(tmp_path) if not r.unreadable]
    assert readable == ["run-valid"]
