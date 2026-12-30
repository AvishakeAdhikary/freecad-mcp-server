"""Execution records: what ran, what each feature is called, what failed.

A record is kept in memory and written as JSON after every step, so a run that
fails part-way (or a server that restarts) can be resumed with
``execute_cad_plan(resume_from=<execution_id>)``.

Node statuses:

``pending``  not started.
``done``     the step finished and the feature exists.
``failed``   the step raised; nothing of it is assumed to exist.
``unknown``  the step timed out. FreeCAD may still be working on it or may
             have finished it, so FreeCAD is asked first when the run resumes.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..bridge.protocol import state_root

PENDING, DONE, FAILED, UNKNOWN = "pending", "done", "failed", "unknown"

_ID_PATTERN = re.compile(r"^[a-f0-9]{12}$")


@dataclass
class NodeRecord:
    id: str
    node_hash: str
    status: str = PENDING
    tree_name: str | None = None
    error: dict | None = None
    seconds: float | None = None


@dataclass
class ExecutionRecord:
    execution_id: str
    plan_id: str
    order: list[str]
    nodes: dict[str, NodeRecord]
    document: dict = field(default_factory=dict)
    status: str = "running"
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)

    @classmethod
    def new(cls, plan_id: str, nodes: list[tuple[str, str]]) -> ExecutionRecord:
        return cls(
            execution_id=uuid.uuid4().hex[:12],
            plan_id=plan_id,
            order=[node_id for node_id, _ in nodes],
            nodes={node_id: NodeRecord(node_id, node_hash) for node_id, node_hash in nodes},
        )

    def ids_with(self, status: str) -> list[str]:
        return [node_id for node_id in self.order if self.nodes[node_id].status == status]

    def features(self) -> dict[str, str]:
        return {i: n.tree_name for i, n in self.nodes.items() if n.status == DONE and n.tree_name}

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=1)

    @classmethod
    def from_json(cls, text: str) -> ExecutionRecord:
        raw = json.loads(text)
        raw["nodes"] = {k: NodeRecord(**v) for k, v in raw["nodes"].items()}
        return cls(**raw)


def default_state_dir() -> Path:
    return state_root() / "executions"


class CheckpointStore:
    """In-memory records, mirrored to ``<state_dir>/<execution_id>.json``.

    Persistence is best effort: if the directory cannot be written, runs still
    work and resume within the same server process.
    """

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory) if directory else default_state_dir()
        self._memory: dict[str, ExecutionRecord] = {}
        self._lock = threading.Lock()
        self.persist_error: str | None = None

    def save(self, record: ExecutionRecord) -> None:
        record.updated = time.time()
        with self._lock:
            self._memory[record.execution_id] = record
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / f"{record.execution_id}.json"
            temp = target.with_suffix(".tmp")
            temp.write_text(record.to_json(), encoding="utf-8")
            temp.replace(target)
            self.persist_error = None
        except OSError as exc:
            self.persist_error = str(exc)

    def load(self, execution_id: str) -> ExecutionRecord | None:
        if not isinstance(execution_id, str) or not _ID_PATTERN.match(execution_id):
            return None  # also keeps arbitrary paths out of the file lookup
        with self._lock:
            if execution_id in self._memory:
                return self._memory[execution_id]
        path = self.directory / f"{execution_id}.json"
        try:
            record = ExecutionRecord.from_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, KeyError):
            return None
        with self._lock:
            self._memory[execution_id] = record
        return record
