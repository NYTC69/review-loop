"""A gate change queued with `queue-gate`, applied by the coordinator just before the gate's first dispatch.

The queue is one file in the run directory. `queue-gate` works while a coordinator holds the run lease, so it never writes
state.json: the coordinator records the change there, with the id of the queue file it settled.
"""
from contextlib import contextmanager
from datetime import datetime
import json
import os
import time
import uuid
from pathlib import Path
from typing import Optional
try:
    from paired_session import timeout_scale
    from paired_session import winplat
except ModuleNotFoundError:
    import timeout_scale
    import winplat

NAME = 'queued-gate.json'
LOCK_NAME = '.gate-queue.lock'
LOCK_TIMEOUT_SECONDS = 30   # the coordinator holds the lock while it checks and applies a change (CLI probes included)
REQUIRED = ('id', 'gate_vendor', 'gate_model', 'timestamp')
OPTIONAL = ('gate_effort', 'gemini_bin')


@contextmanager
def lock(run_dir: Path):
    """Serialize queue writes with the coordinator's apply step. It is not the run lease."""
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(Path(run_dir) / LOCK_NAME, flags, 0o600)
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS * timeout_scale.env_factor()
        while True:
            try:
                winplat.lock_exclusive(fd)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('the gate queue is busy (another command holds ' + LOCK_NAME + '); try again') from None
                time.sleep(0.05)
        try:
            yield
        finally:
            winplat.unlock(fd)
    finally:
        os.close(fd)


def pending(run_dir: Path, state: dict) -> Optional[dict]:
    """The queued change, or None. A file that cannot be read is an error, never "no change"."""
    try:
        row = json.loads((Path(run_dir) / NAME).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f'{NAME} cannot be read ({type(exc).__name__})') from exc
    if (not isinstance(row, dict) or not all(isinstance(row.get(key), str) and row[key] for key in REQUIRED)
            or not all(row.get(key) is None or isinstance(row[key], str) for key in OPTIONAL)):
        raise ValueError(f'{NAME} is malformed')
    return None if row['id'] == state.get('gate_queue_settled') else row


def write(run_dir: Path, write_json, **fields) -> dict:
    """Replace the queued change; the caller holds lock()."""
    row = {'id': str(uuid.uuid4()), **{key: value for key, value in fields.items() if value is not None},
           'timestamp': datetime.now().astimezone().isoformat()}
    write_json(Path(run_dir) / NAME, row)
    return row


def settle(run_dir: Path) -> None:
    """Delete the queue file after its id was saved as settled; a leftover file is then ignored."""
    try:
        (Path(run_dir) / NAME).unlink()
    except OSError:
        pass


def label(row: dict) -> str:
    return (f"{row['gate_vendor']} {row['gate_model']}" + (f" (effort {row['gate_effort']})" if row.get('gate_effort') else '')
            + (f" (--gemini-bin {row['gemini_bin']})" if row.get('gemini_bin') else ''))


def gate_dispatched(state: dict) -> bool:
    """Whether the gate's first dispatch has happened (a failed or interrupted turn counts) or is being prepared."""
    turns = [*(state.get('turns') or []), *(state.get('abandoned_turns') or []), state.get('active') or {},
             state.get('uncertain_active') or {}]
    return bool(state.get('gate_ran') or any(turn.get('role') == 'gate' for turn in turns)
                or (state.get('status') == 'ACTIVE' and state.get('gate_dispatching')))


def summary(run_dir: Path, state: dict) -> Optional[str]:
    """The status line for a queued change."""
    if not isinstance(state, dict):
        return None
    try:
        row = pending(run_dir, state)
    except ValueError as exc:
        return f'Queued gate change: {exc}; replace it with queue-gate, or clear it with resume --gate-vendor and --gate-model'
    return (f"Queued gate change: {label(row)}; created {row['timestamp']}; applied before the gate's first dispatch"
            if row else None)
