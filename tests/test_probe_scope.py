import pytest

from compoundops.diagnose.collector import collect_evidence
from compoundops.executor.factory import build_trusted_commands
from compoundops.executor.fake import FakeExecutor
from compoundops.health.checker import check_health
from compoundops.manifest.loader import ManifestError, load_manifest
from conftest import VALID_MANIFEST


def configure(root, scope="[test]", required="true"):
    text = VALID_MANIFEST.replace("check: mysqladmin ping", f"check: mysqladmin ping\n    environments: {scope}")
    (root / ".ops/project-ops.yaml").write_text(text + f"""
resources:
  disk:
    - path: /remote
      environments: {scope}
diagnose:
  facts:
    - name: remote
      command: docker ps
      environments: {scope}
    - name: layout
      required: {required}
      command: read-layout
    - name: optional
      command: read-extra
""")
    return load_manifest(root)


def test_scoped_probes_and_partial_evidence(tmp_project):
    m = configure(tmp_project)
    ex = FakeExecutor({"read-layout": (1, "one role ok", "Traceback\nPermissionError"), "read-extra": 1})
    bundle = collect_evidence(m, "dev", ex)
    assert bundle.facts_failed == ["layout"]
    assert "PermissionError" in bundle.facts["layout"]
    assert "one role ok" in bundle.facts["layout"]
    assert "optional" in bundle.facts_unavailable
    assert "remote" not in bundle.facts
    assert "mysqladmin ping" not in build_trusted_commands(m, m.environments["dev"])
    check_health(m, "dev", ex)
    assert not any(c.command in ("mysqladmin ping", "docker ps") or "/remote" in c.command for c in ex.calls)
    check_health(m, "test", ex)
    assert any("/remote" in c.command for c in ex.calls)
    assert any(c.command == "mysqladmin ping" for c in ex.calls)


@pytest.mark.parametrize("scope,required", [("[]", "true"), ("[missing]", "true"), ("[test]", "'no'")])
def test_invalid_options(tmp_project, scope, required):
    with pytest.raises(ManifestError):
        configure(tmp_project, scope, required)


@pytest.mark.parametrize("code", [0, 1])
def test_redact_required_fact_before_preview(tmp_project, code):
    from compoundops.safety.policy import SafetyMode
    from test_workflows import make_ctx

    configure(tmp_project)
    ctx = make_ctx(tmp_project, "diagnose", SafetyMode.read)
    value = "secret-prefix-never-show-" + "y" * 180
    ctx.recorder.secret_values = [value]
    ex = FakeExecutor({"read-layout": (code, "x" * 1900 + value + "x" * 200)})
    bundle = collect_evidence(ctx.manifest, "dev", ex, recorder=ctx.recorder)
    assert "secret-prefix" not in bundle.facts["layout"]
