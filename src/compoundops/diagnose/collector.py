"""Evidence collector: the deterministic half of diagnosis.

Collects a read-only evidence bundle so the AGENT can reason over facts
(evidence before diagnosis; the CLI never "sees error -> auto-fix").
Bundle: service probes, log tails, dependency state, system facts, recent
deploy/test runs ("check recent deployments first"), and recalled
experiences (candidates included — the freshest lesson is often unreviewed).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from compoundops.executor.base import Executor
from compoundops.health.checker import check_service, memory_probes
from compoundops.health.probes import fact_commands, log_tail
from compoundops.models.execution import ExecStatus
from compoundops.models.manifest import Manifest, ServiceSpec, service_scope, target_platform
from compoundops.run.query import filter_runs, load_runs
from compoundops.run.recorder import RunRecorder
from compoundops.workflow.base import elide, full_evidence_text, log_output

_RECENT_RUN_TASKS = {"deploy", "test", "rollback"}
_RECENT_RUN_LIMIT = 3


def _bounded(value: str, limit: int, evidence_name: str,
             recorder: RunRecorder | None) -> str:
    """Head preview for the bundle. When the output is long, keep the full
    output in an evidence file and leave a pointer in place — eliding the
    middle dropped container rows exactly when they were needed."""
    if recorder:
        value = recorder.redact(value)
    if len(value) <= limit:
        return value
    if recorder is None:
        return elide(value, limit)
    path = recorder.add_evidence(evidence_name, full_evidence_text(value))
    rel = path.relative_to(recorder.run_dir)
    return (f"{value[:limit]}\n<elided in bundle; full output: {rel} "
            f"({len(value)} bytes)>")


@dataclass
class DiagnoseBundle:
    symptom: str
    service: str | None
    environment: str
    collected_at: str
    facts: dict
    facts_unavailable: list[str] = field(default_factory=list)
    facts_failed: list[str] = field(default_factory=list)
    services: list[dict] = field(default_factory=list)
    services_skipped: list[dict] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    recent_runs: list[dict] = field(default_factory=list)
    recalled: list[dict] = field(default_factory=list)

    @property
    def failing_signals(self) -> list[str]:
        signals = [f"fact {name} failed to run" for name in self.facts_failed]
        for service in self.services:
            if service["status"] == "FAILED":
                cause = ("transport unavailable" if any(
                    c["name"] == "transport" for c in service.get("checks", [])
                ) else "unhealthy (FAILED)")
                signals.append(f"service {service['name']} {cause}")
        signals += [f"service {svc['name']} log channel {i} unavailable"
                    for svc in self.services
                    for i, log in enumerate(svc.get("logs", []), start=1)
                    if log.get("available") is False]
        signals += [f"dependency {d['name']} " + (
                        "transport unavailable" if d.get("transport_failed") else "unreachable")
                    for d in self.dependencies
                    if d.get("status") == "FAIL"]
        ended = {"failed": "failed", "timeout": "timed out", "error": "errored"}
        for r in self.recent_runs:
            word = ended.get(r.get("status"))
            if word is None:
                continue
            detail = (f" ({'; '.join(r['problems'])[:120]})"
                      if r.get("problems") else "")
            signals.append(f"recent {r['task']} run {r['id']} {word}{detail}")
        return signals

    def to_dict(self) -> dict:
        return {
            "symptom": self.symptom,
            "service": self.service,
            "environment": self.environment,
            "collected_at": self.collected_at,
            "facts": self.facts,
            "facts_unavailable": self.facts_unavailable,
            "facts_failed": self.facts_failed,
            "services": self.services,
            "services_skipped": self.services_skipped,
            "dependencies": self.dependencies,
            "recent_runs": self.recent_runs,
            "recalled": self.recalled,
            "failing_signals": self.failing_signals,
        }


def collect_evidence(
    manifest: Manifest,
    env_name: str,
    executor: Executor,
    *,
    service: str | None = None,
    symptom: str = "",
    recalled: list[dict] | None = None,
    recorder: RunRecorder | None = None,
    service_executor=None,
) -> DiagnoseBundle:
    """Collect the read-only evidence bundle. With a recorder, outputs that
    outgrow their bundle preview are also written whole to evidence files.
    service_executor routes each service's probes/logs to its declared host
    role (multi-host); manifest facts stay on the primary."""
    bundle = DiagnoseBundle(
        symptom=symptom,
        service=service,
        environment=env_name,
        collected_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        facts={},
        recalled=recalled if recalled is not None else _recall(manifest, env_name, service, symptom),
    )
    env = manifest.environments[env_name]
    probes = fact_commands(target_platform(env))
    for name in ("os", "disk", "memory"):
        value = "(unavailable)"
        commands = probes.get(name) or memory_probes(bundle.facts["os"])
        for cmd in commands:
            if cmd is None:
                continue
            result = executor.run(cmd, timeout=30)
            if result.ok:
                value = _bounded(result.stdout or result.stderr, 2000,
                                 f"facts/{name}.txt", recorder)
                break
        bundle.facts[name] = value
        if value == "(unavailable)":
            bundle.facts_unavailable.append(name)

    if manifest.diagnose:
        for fact in manifest.diagnose.facts:
            if fact.environments is not None and env_name not in fact.environments:
                continue
            result = executor.run(fact.command, timeout=30)
            if result.ok and (not fact.required or result.stdout.strip()):
                bundle.facts[fact.name] = _bounded(
                    result.stdout or result.stderr or "(no output)", 2000,
                    f"facts/{fact.name}.txt", recorder)
            else:
                bundle.facts_unavailable.append(fact.name)
                error = result.stderr.strip()
                if recorder:
                    error = recorder.redact(error)
                if result.transport_failed:
                    error = error.splitlines()[0] if error else "SSH unavailable"
                reason = error.splitlines()[-1][:160] if error else (
                    "empty output" if result.ok else f"exit={result.exit_code}")
                partial = f"\n{result.stdout}" if fact.required and result.stdout else ""
                bundle.facts[fact.name] = _bounded(
                    f"(command failed: {reason}){partial}", 2000,
                    f"facts/{fact.name}.txt", recorder)
                if fact.required or result.status in (ExecStatus.error, ExecStatus.timeout):
                    bundle.facts_failed.append(fact.name)

    if service is not None:
        targets = [manifest.services[service]]
    else:
        # only services in scope for this environment; skipped
        # ones stay visible in the bundle with their reason
        targets = [svc for svc in manifest.services.values()
                   if service_scope(svc, env) is None]
        bundle.services_skipped = [
            {"name": svc.name, "reason": service_scope(svc, env)}
            for svc in manifest.services.values()
            if service_scope(svc, env) is not None
        ]
    for svc in targets:
        routed = service_executor(svc) if service_executor else executor
        bundle.services.append(_probe_service(
            svc, routed, recorder, target_platform(env, svc.host)))

    for dep in manifest.dependencies_for(env_name):
        if dep.check:
            result = executor.run(dep.check, timeout=30)
            bundle.dependencies.append({
                "name": dep.name, "status": "PASS" if result.ok else "FAIL",
                **({"transport_failed": True} if result.transport_failed else {}),
                "detail": f"exit={result.exit_code}",
            })
        else:
            bundle.dependencies.append(
                {"name": dep.name, "status": "PASS", "detail": "declared without check"})

    bundle.recent_runs = _recent_runs(manifest.root, set(manifest.tasks), env_name=env_name)
    return bundle


def _recall(manifest: Manifest, env_name: str, service: str | None,
            symptom: str) -> list[dict]:
    """Recall experiences for this diagnosis; candidates included (labeled)."""
    from compoundops.experience.recall import RecallQuery, recall
    from compoundops.experience.store import ExperienceStore

    store = ExperienceStore.load(manifest.root)
    hits = recall(
        store,
        RecallQuery(
            task="diagnose",
            components=[service] if service else list(manifest.services),
            environment=env_name,
            symptoms=[symptom] if symptom else None,
            keywords=symptom,
        ),
        top=5,
        include_candidates=True,
    )
    return [dict(h.to_dict(), root_cause=h.experience.root_cause,
                 resolution=h.experience.resolution) for h in hits]


def _probe_service(svc: ServiceSpec, executor: Executor,
                   recorder: RunRecorder | None, platform: str) -> dict:
    health = check_service(svc, executor, platform=platform)
    entry = health.to_dict()
    entry["logs"] = []
    if not svc.logs:
        return entry
    channels = [({"path": p}, log_tail(p, platform)) for p in svc.logs.paths]
    if svc.logs.command:
        channels.append(({"command": svc.logs.command}, svc.logs.command))
    for channel, (source, cmd) in enumerate(channels, start=1):
        result = executor.run(cmd, timeout=30)
        output = log_output(result)
        if not result.ok:
            reason = (result.status.value if result.exit_code is None
                      else f"exit={result.exit_code}")
            if result.stdout:
                output = f"(log unavailable: {reason})\n{output}"
            else:
                detail = output.strip() or reason
                if result.exit_code is None and result.stderr.strip():
                    detail = f"{reason}: {detail}"
                output = f"(no output: {detail})"
        if recorder:
            output = recorder.redact(output)
        tail = _bounded(output, 4000, f"logs/{svc.name}-{channel}.txt", recorder)
        entry["logs"].append({**source, "available": result.ok, "tail": tail or "(no output)"})
    return entry


def _recent_runs(root: Path, extra_tasks: set[str], *, env_name: str) -> list[dict]:
    """Latest deploy/test/rollback runs plus the project's declared tasks."""
    tasks = _RECENT_RUN_TASKS | extra_tasks
    history = filter_runs(load_runs(root), env=env_name)
    runs = [r for r in history if not r.unreadable and r.task in tasks]
    # load_runs orders by start time. Here the most recent completion comes
    # first, with unfinished runs last and stable ID order for ties.
    runs.sort(key=lambda r: r.id)
    runs.sort(key=lambda r: (r.finished_at is not None, r.finished_at_dt), reverse=True)
    return [
        {"id": r.id, "task": r.task, "status": r.status,
         "finished_at": r.finished_at, "problems": r.problems}
        for r in runs[:_RECENT_RUN_LIMIT]
    ]


def render_report(bundle: DiagnoseBundle) -> str:
    d = bundle.to_dict()
    lines = [
        "# Diagnose report",
        "",
        f"- **symptom**: {d['symptom'] or '(none given)'}",
        f"- **service**: {d['service'] or 'all'}",
        f"- **environment**: {d['environment']}",
        f"- **collected_at**: {d['collected_at']}",
        f"- **failing signals**: {', '.join(d['failing_signals']) or 'none'}",
        "",
        f"- **unavailable facts**: {', '.join(d['facts_unavailable']) or 'none'}",
        "## System facts",
    ]
    for name, value in d["facts"].items():
        fact_lines = value.splitlines() or ["?"]
        lines.append(f"- {name}:" if value else f"- ? {name}")
        lines.extend(f"      {ln}" for ln in fact_lines[:20])
        if len(fact_lines) > 20:
            lines.append(f"      ({len(fact_lines) - 20} more lines in bundle)")
            if fact_lines[-1].startswith("<"):  # full-output pointer stays visible
                lines.append(f"      {fact_lines[-1]}")
    lines += ["", "## Services"]
    if (d["symptom"] and not d["failing_signals"]
            and all(svc["status"] == "READY" for svc in d["services"])):
        lines.append("(all services healthy NOW — the symptom may describe a "
                     "transient or past state; see recent runs and service logs)")
    for svc in d["services"]:
        lines.append(f"### {svc['name']}: {svc['status']}")
        for check in svc.get("checks", []):
            lines.append(f"- {check['name']}: {check['status']} — {check['detail']}")
        for log in svc.get("logs", []):
            label = log.get("path") or f"command `{log['command']}`"
            lines.append(f"- log tail {label}:")
            log_lines = log["tail"].splitlines()
            lines.extend(f"      {ln}" for ln in log_lines[:20])
            if len(log_lines) > 20:
                lines.append(f"      ({len(log_lines) - 20} more lines)")
                if log_lines[-1].startswith("<"):  # full-output pointer stays visible
                    lines.append(f"      {log_lines[-1]}")
    if d["services_skipped"]:
        lines += ["", "## Out-of-scope services (not probed)"]
        for s in d["services_skipped"]:
            lines.append(f"- {s['name']}: {s['reason']}")
    lines += ["", "## Dependencies"]
    for dep in d["dependencies"]:
        lines.append(f"- {dep['name']}: {dep['status']} ({dep['detail']})")
    lines += ["", "## Recent deploy/test/rollback runs"]
    if d["recent_runs"]:
        for run in d["recent_runs"]:
            lines.append(f"- {run['id']} [{run['task']}/{run['status']}] "
                         f"finished {run['finished_at']}"
                         + (f" — {run['problems']}" if run["problems"] else ""))
    else:
        lines.append("- (none recorded)")
    lines += ["", "## Recalled experiences"]
    if d["recalled"]:
        for r in d["recalled"]:
            lines.append(
                f"- **{r['id']}** ({r['trust']}, score {r['score']}): {r['title']}")
            lines.append(f"    matched: {', '.join(r['matched']) or '-'}")
            lines.append(f"    root_cause: {r.get('root_cause', '')}"
                         if "root_cause" in r else "")
    else:
        lines.append("- (none)")
    lines += [
        "",
        "## Hypothesis workspace (for the agent / human)",
        "",
        "Evidence before diagnosis: form hypotheses ONLY from the evidence above,",
        "then verify each one before concluding. Propose repairs as a plan",
        "(--mode plan); never mutate the target directly from diagnose.",
        "",
    ]
    return "\n".join(lines)
