"""Execution domain model: what every executor returns, always."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ExecStatus(Enum):
    """Terminal status of one command, decided by explicit precedence.

    Precedence: error > timeout > nonzero exit (failed) > successful.
    Defined once here — the single source of truth (ansible-runner lesson).
    """

    successful = "successful"
    failed = "failed"
    timeout = "timeout"
    error = "error"


@dataclass
class CommandResult:
    command: str
    argv: list[str] | None
    host: str  # "local" or "user@host"
    status: ExecStatus
    exit_code: int | None
    stdout: str
    stderr: str
    started_at: str  # ISO 8601
    finished_at: str  # ISO 8601
    duration_s: float

    @property
    def ok(self) -> bool:
        return self.status is ExecStatus.successful

    @property
    def transport_failed(self) -> bool:
        return self.status is ExecStatus.error and self.exit_code in (255, 0xffffffff)

    def to_dict(self) -> dict:
        return {
            "command": self.command,
            "argv": self.argv,
            "host": self.host,
            "status": self.status.value,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": self.duration_s,
        }

    @classmethod
    def from_dict(cls, d: dict) -> CommandResult:
        return cls(
            command=d["command"],
            argv=d.get("argv"),
            host=d.get("host", "local"),
            status=ExecStatus(d["status"]),
            exit_code=d.get("exit_code"),
            stdout=d.get("stdout", ""),
            stderr=d.get("stderr", ""),
            started_at=d.get("started_at", ""),
            finished_at=d.get("finished_at", ""),
            duration_s=d.get("duration_s", 0.0),
        )
