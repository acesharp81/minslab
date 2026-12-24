"""Attach tested worker images to a still-waiting rollout. No stop, start, or API call."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time


ROOT = Path("/var/lib/poc07-watch-release")
CONTROLLER = Path("/usr/local/sbin/poc07-watch-release")


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=15).strip()


def check_image(role: str, original: str, base: str, image: str) -> dict[str, str]:
    if not (re.fullmatch("[0-9a-f]{64}", original)
            and all(re.fullmatch("sha256:[0-9a-f]{64}", value) for value in (base, image))):
        raise ValueError("immutable image and container IDs required")
    name = f"poc07-national-assembly-{role}-worker"
    actual = docker("inspect", "-f", "{{.Id}} {{.Image}} {{.State.Status}}", name)
    if actual != f"{original} {base} running":
        raise RuntimeError("worker identity or state changed")
    if docker("image", "inspect", "-f", "{{.Id}}", image) != image:
        raise RuntimeError("candidate unavailable")
    layers = [json.loads(docker("image", "inspect", "-f", "{{json .RootFS.Layers}}", tag))
              for tag in (base, image)]
    if layers[1][:len(layers[0])] != layers[0] or len(layers[1]) <= len(layers[0]):
        raise RuntimeError("candidate does not extend the current image")
    return dict(original=original, base=base, image=image)


def replace(path: Path, payload: bytes, mode: int) -> None:
    tmp = path.with_name(path.name + ".pending")
    with tmp.open("xb") as dest:
        tmp.chmod(mode)
        dest.write(payload)
        dest.flush()
        os.fsync(dest.fileno())
    tmp.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected", required=True)
    parser.add_argument("--controller", required=True)
    roles = ["watch", "meeting-brief", "summary"]
    for role in roles:
        parser.add_argument("--"+role, nargs=3, required=True, metavar=("CONTAINER", "BASE", "CANDIDATE"))
    args = vars(parser.parse_args())
    if os.geteuid() != 0:
        raise PermissionError("requires the deployment account")
    os.umask(0o077)
    program = Path(__file__).with_name("guarded_watch.py").read_bytes()
    if hashlib.sha256(program).hexdigest() != args["controller"]:
        raise RuntimeError("controller changed since validation")
    compile(program, str(CONTROLLER), "exec")
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cfg = ROOT / "release.json"
        state = json.loads((ROOT / "state.json").read_bytes())
        release = json.loads(cfg.read_bytes())
        if (state["phase"] != "waiting" or "candidate" in state or "workers" in release
                or release["image"] != args["expected"] or release["expires"] < time.time()):
            raise RuntimeError("rollout is no longer waiting")
        pinned = {role: check_image(role, *args[role.replace("-", "_")]) for role in roles}
        watch = pinned.pop("watch")
        if release["original"] != watch["original"]:
            raise RuntimeError("watch worker changed")
        before = ROOT / "before-bundle"
        before.mkdir(mode=0o700)
        replace(before / "release.json", cfg.read_bytes(), 0o600)
        replace(before / "controller", CONTROLLER.read_bytes(), 0o700)
        release.update(image=watch["image"], workers=pinned)
        # The new controller can also handle the old single-worker configuration.
        replace(CONTROLLER, program, 0o700)
        replace(cfg, json.dumps(release).encode(), 0o600)
        print("waiting", "watch", *pinned)


if __name__ == "__main__":
    main()
