"""Workflow context and result contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from compoundops.executor.base import Executor
from compoundops.models.execution import CommandResult
from compoundops.models.manifest import ServiceSpec
from compoundops.models.manifest import Manifest
from compoundops.models.run import RunStatus
from compoundops.run.approvals import (
    ApprovalLedger, ledger_path, plan_digest, verify_for_apply,
)
from compoundops.run.recorder import RunRecorder
from compoundops.safety.policy import SafetyMode

# In-context previews (bundle values, terminal lines) are elided loudly:
# head+tail with an explicit marker so nobody trusts an invented middle
# (claude-mem lesson). Evidence FILES are the archival record — they keep
# the full output and must never be spliced mid-text (a spliced
# marker made JSON evidence unparseable and dropped the middle of
# `docker ps -a` container evidence).
_ELIDE_LIMIT = 16_000
# Upper bound for one evidence file: generous enough that realistic command
# output survives whole; if exceeded, the note goes at the END, not inside.
EVIDENCE_FULL_LIMIT = 1_048_576  # 1 MiB


def elide(text: str, limit: int = _ELIDE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = int(limit * 0.3)
    omitted = len(text) - head - tail
    return f"{text[:head]}\n<elided {omitted} bytes>\n{text[-tail:]}"


def full_evidence_text(text: str, cap: int = EVIDENCE_FULL_LIMIT) -> str:
    """Content for an evidence file: the full output, or — beyond the cap —
    the head with an explicit note appended at the end, never a splice
    inside the content."""
    if len(text) <= cap:
        return text
    return (f"{text[:cap]}\n\n<evidence capped: kept first {cap} of "
            f"{len(text)} bytes (output exceeded the evidence file limit)>")


def gate_protected_apply(ctx: "WorkflowContext", *, task: str,
                         command: str) -> tuple[bool, str, list[dict]]:
    """Protected-apply approval chain: the --approve flag alone
    no longer opens the gate — a human must have run `compoundops approve`
    at a terminal for THIS plan digest. Returns (passed, message,
    approvals-to-record); matching ledger entries are consumed on pass."""
    from compoundops.safety.policy import check_approval

    needs, reason = check_approval(ctx.env, ctx.mode)
    if not needs:
        return True, "", []
    if not ctx.options.get("approve"):
        return False, reason, []
    digest = plan_digest(ctx.manifest.project.name, ctx.env_name, task,
                         command)
    ok, msg, entries = verify_for_apply(
        ledger_path(ctx.manifest.root), digest=digest, env=ctx.env_name,
        task=task, now=datetime.now().astimezone(),
        two_person=bool(getattr(ctx.env, "two_person_approval", False)))
    if not ok:
        return False, msg, []
    ApprovalLedger(ledger_path(ctx.manifest.root)).consume(entries)
    approvals = [{"digest": digest, "actor": e.get("actor"),
                  "at": e.get("at")} for e in entries]
    return True, "", approvals


def log_output(result: CommandResult) -> str:
    """Preserve both streams without guessing their interleaving."""
    if result.stdout and result.stderr:
        return f"{result.stdout}\n--- stderr ---\n{result.stderr}"
    return result.stdout or result.stderr


def record_action_output(recorder: RunRecorder, stem: str, result: CommandResult) -> str:
    """Write a manifest action's full output as evidence/<stem>-output.txt.

    Always written, success or failure — the pilot lesson: a failed deploy
    with no captured log is undiagnosable. Returns the evidence filename.
    """
    output = result.stdout + (f"\n--- stderr ---\n{result.stderr}" if result.stderr else "")
    if not output.strip():
        output = "(no output captured)"
    path = recorder.add_evidence(f"{stem}-output.txt", full_evidence_text(output))
    return path.name


@dataclass
class WorkflowContext:
    manifest: Manifest
    env_name: str
    mode: SafetyMode
    executor: Executor
    recorder: RunRecorder
    options: dict = field(default_factory=dict)  # approve, service, symptom, ...
    # role -> executor map (multi-host); None routes everything
    # through `executor` (single-target manifests and older call sites)
    executors: dict | None = None

    def executor_for(self, service: ServiceSpec) -> Executor:
        """The executor for a service's declared host role (default target
        when unassigned or when no role map was provided)."""
        if self.executors is None or not service.host:
            return self.executor
        return self.executors.get(service.host, self.executor)

    @property
    def env(self):
        return self.manifest.environments[self.env_name]

    @property
    def action_cwd(self) -> str | None:
        """cwd for manifest-declared actions (test/deploy/rollback)."""
        if self.env.type == "local":
            return str(self.manifest.root)
        return self.env.workdir


@dataclass
class WorkflowResult:
    status: RunStatus
    exit_code: int  # 0 ok / 1 failed / 2 blocked / 3 config
    payload: dict
    human: list[str] = field(default_factory=list)

    def human_text(self) -> str:
        return "\n".join(self.human)
