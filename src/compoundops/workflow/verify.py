"""verify workflow: health + critical-log scan -> READY/DEGRADED/FAILED."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from compoundops.health.checker import check_health
from compoundops.health.probes import log_tail
from compoundops.models.manifest import service_scope, target_platform
from compoundops.models.run import RunStatus, RunStep
from compoundops.safety.policy import check_workflow
from compoundops.workflow.base import WorkflowContext, WorkflowResult, log_output

from compoundops.workflow.log_window import classify

_ERROR_PATTERN = re.compile(r"error|fatal|traceback|exception|critical", re.IGNORECASE)


def run(ctx: WorkflowContext) -> WorkflowResult:
    ok, reason = check_workflow("verify", ctx.mode)
    if not ok:
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": reason}, [reason])

    report = check_health(ctx.manifest, ctx.env_name, ctx.executor,
                          service_executor=ctx.executor_for)

    findings = []
    history = []
    now = datetime.now(timezone.utc)
    for service in ctx.manifest.services.values():
        if service_scope(service, ctx.env) is not None:
            continue  # out of scope for this environment
        if not service.logs:
            continue
        channels: list[tuple[str, str]] = []  # (label, command)
        if service.logs.paths:
            channels += [(f"path {p}", log_tail(p, target_platform(ctx.env, service.host)))
                         for p in service.logs.paths]
        if service.logs.command:
            channels.append((f"command `{service.logs.command}`",
                             service.logs.command))
        for label, cmd in channels:
            result = ctx.executor_for(service).run(cmd, timeout=30)
            output = log_output(result)
            hits = []
            uncertain = False
            if _ERROR_PATTERN.search(output):
                # Redact the whole stream before taking excerpts (secrets can
                # span lines). A masked keyword must still degrade verification.
                safe = ctx.recorder.redact(output)
                lines = [ln.strip() for ln in safe.splitlines() if _ERROR_PATTERN.search(ln)]
                raw_count = sum(bool(_ERROR_PATTERN.search(ln)) for ln in output.splitlines())
                if len(lines) < raw_count:
                    lines.append("error in redacted log content")
                active, old, uncertain = classify(lines, service.logs, now)
                hits = [line[:200] for line in active[:5]]
                if old:
                    history.append({"service": service.name, "channel": label,
                                    "lines": old, "window_seconds": service.logs.window_seconds})
            if not result.ok:
                reason = ctx.recorder.redact(result.stderr).strip()
                if not reason:
                    reason = (f"exit={result.exit_code}" if result.exit_code is not None
                              else result.status.value)
                hits.insert(0, "log unavailable: " + reason.splitlines()[0][:200])
            if hits:
                findings.append({"service": service.name, "channel": label,
                                 "available": result.ok, "lines": hits, "time_uncertain": uncertain})
    ctx.recorder.add_step(RunStep("health", "successful",
                                  f"overall={report.overall}"))
    ctx.recorder.add_step(RunStep("logs", "successful",
                                  f"{len(findings)} log channel(s) with findings"))

    status = report.overall
    if findings and status != "FAILED":
        status = "DEGRADED"
    payload = {"status": status, "health": report.to_dict(), "log_findings": findings,
               "log_history": history, "checked_at": now.isoformat()}
    ctx.recorder.add_json_evidence("verify.json", payload)

    run_status = RunStatus.successful if status != "FAILED" else RunStatus.failed
    ctx.recorder.finish(
        run_status,
        problems=[f"verification status {status}"] if status != "READY" else [],
        resolution=f"verified status: {status}",
    )
    human = [f"verify {ctx.manifest.project.name}/{ctx.env_name}: {status}"]
    for finding in findings:
        issue = "errors in" if finding["available"] else "log unavailable for"
        human.append(f"  ! {finding['service']}: {issue} {finding['channel']}")
    human.append(f"  run record: {ctx.recorder.run_dir}")
    return WorkflowResult(run_status, 1 if status == "FAILED" else 0,
                          ctx.recorder.redact_data(payload), human)
