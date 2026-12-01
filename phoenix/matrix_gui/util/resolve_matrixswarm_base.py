from pathlib import Path
import os

def resolve_matrixswarm_base():
    # 1. Env override
    env_path = os.getenv("MATRIXSWARM_PATH")
    if env_path:
        return Path(env_path).expanduser().resolve()

    # 2. .swarm pointer in cwd or parents
    here = Path.cwd()
    for parent in [here] + list(here.parents):
        swarm = parent / ".swarm"
        if swarm.exists():
            try:
                target = Path(swarm.read_text().strip()).expanduser().resolve()
                if (target / ".matrix").exists():
                    return target
            except Exception as e:
                print(f"[ERROR] Could not read .swarm file: {e}")

    # 3. Local .matrixswarm dir?
    possible = here / ".matrixswarm"
    if possible.exists() and (possible / ".matrix").exists():
        return possible

    # A desktop launcher may start in a read-only system directory. Use a
    # predictable user-owned location when no explicit workspace is configured.
    if os.name == "nt":
        data_home = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return data_home / "MatrixSwarm"
    data_home = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data_home / "matrixswarm"
