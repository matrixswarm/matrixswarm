"""Spawn observations shared by the health monitor and Agent Doctor."""
import heapq
import os
import re
import stat
import time


_RECORD = re.compile(r"([0-9]{20})_([0-9a-fA-F-]{36})\.spawn")


def scan_spawns(directory, now, flip_threshold=3, flip_window=60):
    """Read metadata once. CoreSpawner's timestamp and UUID are in the name.

    YYYYmmddHHMMSSffffff is sortable but cannot be subtracted as seconds.
    Use the same file modification clock as Phoenix live diagnostics.
    """
    count = recent = 0
    latest = []
    uncertain = False
    with os.scandir(directory) as entries:
        for entry in entries:
            match = _RECORD.fullmatch(entry.name)
            if not match:
                uncertain = True
                continue
            info = entry.stat(follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not 1 <= info.st_mtime <= now):
                uncertain = True
                continue
            count += 1
            if now - info.st_mtime <= flip_window:
                recent += 1
            heapq.heappush(latest, match.groups())
            if len(latest) > 5:
                heapq.heappop(latest)
    records = [{"timestamp": stamp, "note": uid} for stamp, uid in sorted(latest, reverse=True)]
    active = recent >= flip_threshold
    return {"count": count, "latest_timestamp": int(records[0]["timestamp"]) if records else None,
            "recent_count": recent, "flip_tripping": None if uncertain and not active else active,
            "spawn_info": records}


def analyze_spawn_records(comm_root, agent_id, flip_threshold=3, flip_window=60, spawn_dir="spawn"):
    """Path-based entry point for Agent Doctor."""
    try:
        return scan_spawns(os.path.join(comm_root, agent_id, spawn_dir), time.time(),
                           flip_threshold, flip_window)
    except OSError as exc:
        return {"count": 0, "latest_timestamp": None, "flip_tripping": None, "error": str(exc)}
