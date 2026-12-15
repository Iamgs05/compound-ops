"""Tests for the health checker: probes, aggregation, resources, warnings."""

import pytest

from compoundops.executor.fake import FakeExecutor
from compoundops.health.checker import check_health, parse_disk_percent
from compoundops.manifest.loader import load_manifest

DF_90 = (
    "Filesystem      Size   Used  Avail Capacity Mounted on\n"
    "/dev/disk3s1   500Gi  450Gi   50Gi    90% /\n"
)


class TestFakeExecutorPolicy:
    def test_policy_callable_drives_exit_codes(self):
        ex = FakeExecutor(policy=lambda cmd: 1 if "8000" in cmd else 0)
        assert ex.run("curl http://x:8000/h").exit_code == 1
        assert ex.run("curl http://x/h").exit_code == 0

    def test_exact_script_beats_policy(self):
        ex = FakeExecutor(script={"special": 5}, policy=lambda cmd: 0)
        assert ex.run("special").exit_code == 5

    def test_policy_can_return_stdout(self):
        ex = FakeExecutor(policy=lambda cmd: (0, "200") if "http_code" in cmd else 0)
        assert "200" in ex.run("curl -w %http_code http://x").stdout


class TestProbes:
    def test_http_probe_uses_curl_and_reads_status_code(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: (0, "200") if "http_code" in c else 0)
        report = check_health(load_manifest(tmp_project), "dev", ex)
        api = report.service("api")
        assert api.status == "READY"
        assert "200" in api.checks[0].detail

    def test_process_probe_uses_pgrep_pattern(self, tmp_project):
        ex = FakeExecutor()
        check_health(load_manifest(tmp_project), "dev", ex)
        assert any("pgrep -f vector_search" in c.command for c in ex.calls)

    def test_port_probe_passes_when_open(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: p}\n"
            "environments: {dev: {type: local}}\n"
            "services:\n  cache:\n    type: process\n"
            "    health: {type: port, port: 6379}\n"
        )
        report = check_health(load_manifest(tmp_path), "dev", FakeExecutor())
        assert report.service("cache").status == "READY"

    def test_service_without_health_is_ready_with_note(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: p}\n"
            "environments: {dev: {type: local}}\n"
            "services:\n  batch:\n    type: process\n"
        )
        report = check_health(load_manifest(tmp_path), "dev", FakeExecutor())
        batch = report.service("batch")
        assert batch.status == "READY"
        assert any("no health check" in c.detail for c in batch.checks)


class TestAggregation:
    def test_all_pass_overall_ready(self, tmp_project, healthy_disk):
        report = check_health(load_manifest(tmp_project), "dev", FakeExecutor(script=healthy_disk))
        assert report.overall == "READY"
        assert all(s.status == "READY" for s in report.services)

    def test_failing_service_health_fails_overall(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: 1 if "8000" in c else 0)
        report = check_health(load_manifest(tmp_project), "dev", ex)
        assert report.service("api").status == "FAILED"
        assert report.service("frontend").status == "READY"
        assert report.overall == "FAILED"

    def test_dependency_failure_degrades_not_fails(self, tmp_project, healthy_disk):
        ex = FakeExecutor(script=healthy_disk, policy=lambda c: 1 if "mysqladmin" in c else 0)
        report = check_health(load_manifest(tmp_project), "dev", ex)
        assert report.overall == "DEGRADED"
        assert all(s.status == "READY" for s in report.services)

    def test_report_serializes(self, tmp_project, healthy_disk):
        report = check_health(load_manifest(tmp_project), "dev", FakeExecutor(script=healthy_disk))
        d = report.to_dict()
        assert d["overall"] == "READY"
        assert {s["name"] for s in d["services"]} == {"api", "vector-search", "frontend"}
        assert isinstance(d["dependencies"], list)


class TestResources:
    def test_parse_disk_percent(self):
        df = (
            "Filesystem      Size   Used  Avail Capacity Mounted on\n"
            "/dev/disk3s1   500Gi  300Gi  200Gi    60% /\n"
        )
        assert parse_disk_percent(df) == 60

    def test_high_disk_usage_warns(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: (0, DF_90) if c.startswith("df") else 0)
        report = check_health(load_manifest(tmp_project), "dev", ex)
        assert any("disk" in w.lower() for w in report.warnings)
        assert report.overall == "DEGRADED"
        assert report.resources["disk_percent"] == 90

    def test_normal_disk_no_warning(self, tmp_project):
        df60 = DF_90.replace("90%", "60%")
        ex = FakeExecutor(policy=lambda c: (0, df60) if c.startswith("df") else 0)
        report = check_health(load_manifest(tmp_project), "dev", ex)
        assert not report.warnings

    def _scoped_project(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir(exist_ok=True)
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "resources:\n  disk:\n    - path: /data1\n      warn_percent: 90\n"
            "    - path: /home\n      warn_percent: 50\n")

    def test_scoped_disk_warnings_carry_path_and_threshold(self, tmp_path):
        self._scoped_project(tmp_path)

        def policy(cmd):
            if "/data1" in cmd:
                return (0, "Filesystem Size Used Avail Use% Mounted on\n"
                           "/dev/sda1 100G 90G 10G 90% /data1")
            return (0, "Filesystem Size Used Avail Use% Mounted on\n"
                       "/dev/sda2 100G 60G 40G 60% /home")

        report = check_health(load_manifest(tmp_path), "dev",
                              FakeExecutor(policy=policy))
        assert report.warnings == [
            "disk usage 90% on /data1 (threshold 90%)",
            "disk usage 60% on /home (threshold 50%)",
        ]
        assert report.resources["disk_percent"] == 90
        assert report.resources["disk_paths"][0] == {
            "path": "/data1", "percent": 90, "warn_percent": 90}
        assert report.overall == "DEGRADED"

    def test_scoped_disk_healthy_when_under_threshold(self, tmp_path):
        self._scoped_project(tmp_path)

        report = check_health(load_manifest(tmp_path), "dev", FakeExecutor(policy=lambda c: (
            0, "Filesystem Size Used Avail Use% Mounted on\n"
               "/dev/sda2 100G 40G 60G 40% /home")))
        assert report.warnings == []
        assert report.overall != "FAILED"

    def test_default_manifest_uses_single_dot_rule(self, tmp_project):
        report = check_health(load_manifest(tmp_project), "dev", FakeExecutor())
        assert report.resources["disk_paths"] == [
            {"path": ".", "percent": None, "warn_percent": 85}]


class TestMemoryProbes:
    def test_linux_gets_free_only(self):
        from compoundops.health.checker import memory_probes
        assert memory_probes("Linux srv 5.15.0-91 x86_64") == ("free -m", None)

    def test_darwin_gets_vmstat_only(self):
        from compoundops.health.checker import memory_probes
        assert memory_probes("Darwin mac.local 24.0.0 Darwin Kernel Version 24") == ("vm_stat", None)

    def test_unknown_keeps_try_both(self):
        from compoundops.health.checker import memory_probes
        assert memory_probes("(unavailable)") == ("free -m", "vm_stat")


class TestEnvironmentScopedServices:
    @pytest.fixture
    def scoped_project(self, tmp_path):
        from test_manifest import SCOPED_MANIFEST, write_manifest
        return write_manifest(tmp_path, SCOPED_MANIFEST)

    def test_second_topology_env_skips_foreign_services(self, scoped_project, healthy_disk):
        report = check_health(load_manifest(scoped_project), "site-b",
                              FakeExecutor(script=healthy_disk))
        statuses = {s.name: s.status for s in report.services}
        assert statuses == {"web": "SKIPPED", "extract": "SKIPPED",
                            "ingest": "READY", "shared-api": "READY"}
        assert report.overall == "READY"

    def test_skip_reason_recorded_in_checks(self, scoped_project):
        report = check_health(load_manifest(scoped_project), "site-b",
                              FakeExecutor())
        web = report.service("web")
        assert web.checks[0].name == "scope"
        assert ("host role 'web' not present in environment 'site-b'"
                in web.checks[0].detail)

    def test_environments_list_scopes_service(self, scoped_project):
        report = check_health(load_manifest(scoped_project), "lab",
                              FakeExecutor())
        assert report.service("shared-api").status == "SKIPPED"
        assert ("not scoped to environment 'lab'"
                in report.service("shared-api").checks[0].detail)

    def test_first_topology_unchanged(self, scoped_project, healthy_disk):
        report = check_health(load_manifest(scoped_project), "cluster-a",
                              FakeExecutor(script=healthy_disk))
        statuses = {s.name: s.status for s in report.services}
        # cluster-a owns web/extract; ingest belongs to the site-b topology
        assert statuses == {"web": "READY", "extract": "READY",
                            "ingest": "SKIPPED", "shared-api": "READY"}
        assert report.overall == "READY"

    def test_legacy_env_without_hosts_still_probes_host_services(self, tmp_project):
        # conftest manifest: vector-search.host=compute, env 'dev' has no
        # hosts table -> legacy fallback, still probed (no regression)
        report = check_health(load_manifest(tmp_project), "dev", FakeExecutor())
        assert report.service("vector-search").status == "READY"


@pytest.mark.parametrize("response", [(1, "", "missing"), (0, ""), (0, "unknown")])
def test_unavailable_disk_degrades_health(tmp_project, response):
    ex = FakeExecutor(script={"df -h .": response})
    report = check_health(load_manifest(tmp_project), "dev", ex)
    assert report.overall == "DEGRADED"
    assert report.resources["disk_percent"] is None
    assert report.warnings == ["disk usage unavailable on ."]


def test_unavailable_disk_preserves_other_measurements(tmp_project):
    with (tmp_project / ".ops/project-ops.yaml").open("a") as manifest:
        manifest.write("resources: {disk: [{path: /missing}, {path: /data}]}\n")
    ex = FakeExecutor(script={"df -h /missing": 1,
                              "df -h /data": (0, DF_90.replace("90%", "60%"))})
    report = check_health(load_manifest(tmp_project), "dev", ex)
    assert report.resources["disk_percent"] == 60
    assert report.warnings == ["disk usage unavailable on /missing"]
    assert report.overall == "DEGRADED"
