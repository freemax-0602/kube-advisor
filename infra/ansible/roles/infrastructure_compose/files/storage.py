"""Provision explicitly owned external volumes and refuse missing live storage."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def record(path, value):
    temp = path.with_suffix(".new")
    with temp.open("w") as file:
        file.write(value)
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)


def ensure(root, project):
    state = root / "state"
    names = [f"{project}_{service}_data" for service in ("postgresql", "rabbitmq")]
    available = set(docker("volume", "ls", "-q").splitlines())
    project_file = state / "volume-project"
    if project_file.exists() and project_file.read_text() != project:
        raise RuntimeError("Project identity changed; stop for storage recovery")
    if not project_file.exists() and (list(state.glob("*.ready")) or (state / "volume-owner").exists()):
        raise RuntimeError("Existing volume state needs project identity verification")
    owner_file = state / "volume-owner"
    changed = False
    if not owner_file.exists():
        if available.intersection(names):
            raise RuntimeError("Existing volume without ownership record")
        record(project_file, project)
        record(owner_file, str(uuid.uuid4()))
        changed = True
    owner = owner_file.read_text()
    for name in names:
        ready = state / (name + ".ready")
        if name not in available:
            if ready.exists():
                raise RuntimeError(f"Managed volume missing: {name}. Recover data before deployment.")
            docker("volume", "create", "--label", "io.kubesentinel.volume-owner=" + owner, name)
            changed = True
        info = json.loads(docker("volume", "inspect", name))[0]
        if (info.get("Labels") or {}).get("io.kubesentinel.volume-owner") != owner or info["Driver"] != "local":
            raise RuntimeError(f"Unmanaged volume: {name}")
        if not ready.exists():
            record(ready, owner)
            changed = True
    return changed


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    with (folder / "state/volume.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print("changed" if ensure(folder, sys.argv[2]) else "ok")
