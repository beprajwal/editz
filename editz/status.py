"""Per-stage status files: status/<stage>.status.json (or status/<reel>/<stage>.status.json)."""
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import typer
from pydantic import BaseModel, ConfigDict

from editz.fsutil import read_json, write_json

State = Literal["ok", "failed", "skipped"]


class StageStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str
    status: State
    error: str | None = None
    duration_s: float
    started_at: datetime


def status_path(project_dir: Path, stage: str, reel: int | None = None) -> Path:
    base = project_dir / "status"
    if reel is not None:
        base = base / str(reel)
    return base / f"{stage}.status.json"


def write_status(project_dir: Path, status: StageStatus, reel: int | None = None) -> Path:
    path = status_path(project_dir, status.stage, reel)
    write_json(path, status.model_dump(mode="json"))
    return path


def read_status(project_dir: Path, stage: str, reel: int | None = None) -> StageStatus | None:
    path = status_path(project_dir, stage, reel)
    if not path.exists():
        return None
    return StageStatus.model_validate(read_json(path))


def outputs_exist(outputs: Sequence[Path]) -> bool:
    """True when every output exists: the stage can be skipped on a re-run."""
    return bool(outputs) and all(p.exists() for p in outputs)


class StageRun:
    def __init__(self) -> None:
        self.skipped_reason: str | None = None

    def skip(self, reason: str) -> None:
        """Mark the stage as skipped (e.g. outputs already exist). The with-block should then return."""
        self.skipped_reason = reason


@contextmanager
def stage(
    project_dir: Path,
    name: str,
    reel: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Iterator[StageRun]:
    """Record a stage's outcome. Exceptions (incl. Ctrl-C) are recorded as `failed` and re-raised."""
    started_at = now()
    t0 = clock()
    run = StageRun()

    def record(state: State, error: str | None) -> None:
        write_status(
            project_dir,
            StageStatus(stage=name, status=state, error=error, duration_s=round(clock() - t0, 3), started_at=started_at),
            reel,
        )

    def record_success() -> None:
        if run.skipped_reason is not None:
            record("skipped", run.skipped_reason)
        else:
            record("ok", None)

    try:
        yield run
    except (SystemExit, typer.Exit) as e:
        code = getattr(e, "exit_code", getattr(e, "code", None))
        if code in (0, None):  # a clean early exit is not a failure
            record_success()
        else:
            record("failed", f"exit {code}")
        raise
    except KeyboardInterrupt:
        record("failed", "interrupted")
        raise
    except BaseException as e:
        record("failed", str(e) or type(e).__name__)
        raise
    record_success()
