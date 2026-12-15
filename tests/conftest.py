"""Shared fixtures for CompoundOps tests."""

import os
import sys
from pathlib import Path

import pytest

VALID_MANIFEST = """\
project:
  name: demo-app
  description: Fixture project

environments:
  dev:
    type: local
  test:
    type: ssh
    host: test-host
    user: deploy
    workdir: /srv/demo
  prod:
    type: ssh
    host: prod-host
    user: deploy
    protected: true
    hosts:
      web:
        host: web-prod
        user: deploy
      compute:
        host: compute-prod
        user: deploy

services:
  api:
    type: process
    health:
      type: http
      url: http://localhost:8000/health
    logs:
      paths: [logs/api.log]
  vector-search:
    type: process
    host: compute
    health:
      type: process
      pattern: vector_search
  frontend:
    type: nginx
    health:
      type: http
      url: http://localhost/

dependencies:
  - name: mysql
    check: mysqladmin ping
  - name: redis
    check: redis-cli ping

test:
  command: ./scripts/test.sh
  timeout: 600
deploy:
  command: ./scripts/deploy.sh
rollback:
  command: ./scripts/rollback.sh

read_only_commands: [bin/status.sh]
secrets: [MYSQL_PASSWORD]
"""


@pytest.fixture
def tmp_project(tmp_path: Path) -> Path:
    """A project directory with a valid .ops/project-ops.yaml."""
    ops = tmp_path / ".ops"
    ops.mkdir()
    (ops / "project-ops.yaml").write_text(VALID_MANIFEST)
    return tmp_path


def doc_test_env(repo: Path, home: Path) -> dict[str, str]:
    """Hermetic environment for the doc-rot tests.

    The documented commands run with a minimal PATH plus the directory of THIS
    interpreter, so `$COMPOUNDOPS` and the demos' `python3` resolve to whatever
    venv pytest runs in — regardless of what that venv is named or where it is.
    """
    return {
        "PATH": ":".join([
            os.path.dirname(os.path.abspath(sys.executable)),
            "/usr/bin", "/bin", "/usr/sbin", "/sbin",
        ]),
        "HOME": str(home),
        "PYTHONPATH": str(repo / "src"),
        "COMPOUNDOPS": f"{sys.executable} -m compoundops",
    }


@pytest.fixture
def healthy_disk():
    """Script a measurable default disk for tests isolating other probes."""
    return {"df -h .": (0, "Filesystem Size Used Avail Use% Mounted on\n"
                           "/dev/sda1 100G 60G 40G 60% /\n")}
