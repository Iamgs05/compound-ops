"""diagnose workflow: Symptom -> Recall -> Evidence Collection -> Report.

The CLI stays deterministic: it collects evidence and recalled experiences
and emits bundle + report. Hypothesis formation, root-cause reasoning, and
repair planning are the agent's job reading that output. Exit codes encode
severity for scripting: 0 collected clean, 1 collected with failing
signals, 2 blocked by policy.
"""

from __future__ import annotations

import yaml

from compoundops.diagnose.collector import collect_evidence, render_report
from compoundops.models.manifest import service_scope
from compoundops.models.run import RunStatus, RunStep
from compoundops.safety.policy import check_workflow
from compoundops.workflow.base import WorkflowContext, WorkflowResult


def run(ctx: WorkflowContext) -> WorkflowResult:
    ok, reason = check_workflow("diagnose", ctx.mode)
    if not ok:
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": reason}, [reason])

    symptom = str(ctx.options.get("symptom") or "")
    service = ctx.options.get("service")

    if service and service not in ctx.manifest.services:
        msg = (f"unknown service '{service}' "
               f"(manifest defines: {', '.join(ctx.manifest.services)})")
        return WorkflowResult(RunStatus.error, 3, {"error": msg}, [msg])

    if service is not None:
        scope_reason = service_scope(ctx.manifest.services[service], ctx.env)
        if scope_reason is not None:
            msg = (f"service '{service}' is not in scope for environment "
                   f"'{ctx.env_name}': {scope_reason}")
            return WorkflowResult(RunStatus.error, 3, {"error": msg}, [msg])

    # Recall + evidence collection (collector recalls with candidates included)
    bundle = collect_evidence(
        ctx.manifest, ctx.env_name, ctx.executor,
        service=service, symptom=symptom, recorder=ctx.recorder,
        service_executor=ctx.executor_for,
    )
    recalled_ids = [r["id"] for r in bundle.recalled]
    ctx.recorder.add_step(RunStep(
        "recall", "successful",
        f"{len(recalled_ids)} experience(s) recalled"
        + (f": {', '.join(recalled_ids)}" if recalled_ids else ""),
    ))
    report = render_report(bundle)
    payload = ctx.recorder.redact_data(bundle.to_dict())
    bundle_path = ctx.recorder.add_evidence(
        "diagnose-bundle.yaml", yaml.safe_dump(payload, sort_keys=False,
                                               allow_unicode=True))
    report_path = ctx.recorder.add_evidence("diagnose-report.md", report)
    failing = bundle.failing_signals
    ctx.recorder.add_step(RunStep(
        "evidence", "successful",
        f"{len(bundle.services)} service(s), {len(failing)} failing signal(s)",
        evidence=[bundle_path.name, report_path.name],
    ))
    problems = ([symptom] if symptom else []) + [
        s for s in failing if s != symptom
    ]
    ctx.recorder.finish(
        RunStatus.successful,
        problems=problems,
        resolution="evidence collected; hypothesis formation is the agent's job "
                   "(see diagnose-report.md)",
        recalled=recalled_ids,
    )
    payload["report"] = str(report_path)
    payload["bundle"] = str(bundle_path)
    human = [f"diagnose {ctx.manifest.project.name}/{ctx.env_name}: "
             f"{len(failing)} failing signal(s)"]
    for signal in failing:
        human.append(f"  ! {signal}")
    for run in bundle.recent_runs:
        if run["status"] != "successful":
            human.append(f"  recent: {run['id']} [{run['task']}/{run['status']}]")
    for r in payload["recalled"]:
        human.append(f"  recalled {r['id']} ({r['trust']}): {r['title']}")
    human += [f"  report: {report_path}", f"  run record: {ctx.recorder.run_dir}"]
    exit_code = 1 if failing else 0
    return WorkflowResult(RunStatus.successful, exit_code, payload, human)
