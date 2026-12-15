"""Cross-process exclusion for chat turns and the ControlDeck updater."""
from __future__ import annotations

import fcntl
from pathlib import Path
from typing import BinaryIO


def try_acquire(directory: Path, *, update: bool = False) -> BinaryIO | None:
    """Keep the returned handle open until the turn/update is completely finished."""
    directory.mkdir(parents=True, exist_ok=True)
    # Shared readers and the updater must always use the same inode. Do not unlink.
    handle = (directory / "chat-update.lock").open("ab")
    try:
        fcntl.flock(handle.fileno(), (fcntl.LOCK_EX if update else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    except BaseException:
        handle.close()
        raise
    return handle
