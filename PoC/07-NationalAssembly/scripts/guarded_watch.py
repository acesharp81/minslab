#!/usr/bin/env python3
"""Local idle gate for the watch worker and deferred backup. No API or notification calls."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path("/var/lib/poc07-watch-release")
CONFIG = ROOT / "release.json"
STATE = ROOT / "state.json"
CONTROL = ROOT / "control" / "modes"
BACKUPS = Path("/var/backups/poc07-core")
SERVICE = "poc07-core-daily.service"
NAME = "poc07-national-assembly-watch-worker"
NEXT = NAME + "-candidate"
OLD = NAME + "-retained"
DB = "poc07-national-assembly-db"
KST = timezone(timedelta(hours=9))
IDLE_SECONDS = 600
ALLOWED = {"WATCH_TEST_BROADCASTS_ENABLED", "WATCH_ALERTS_ENABLED", "WATCH_KAKAO_ENABLED",
           "WATCH_LLM_ENABLED", "DATABASE_URL", "POC07_DB_POOL_SIZE"}
SQL = """
SELECT (SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'),
       (SELECT count(*) FROM live_broadcasts b LEFT JOIN watch_broadcast_signals s ON s.broadcast_id=b.id
         WHERE b.ended_at>=now()-interval '10 minutes'
           OR (s.state='RECESS' AND b.ended_at>=now()-interval '1 day'
               -- The last observation can be a recess *before* the broadcast ended.
               -- Only retire it for deployment after both capture and the report
               -- are complete. Leave the underlying signal and its alerts intact.
               AND NOT EXISTS (
                 SELECT 1 FROM meeting_brief_progress p
                 WHERE p.broadcast_id=b.id AND b.source_system='assembly.webcast.go.kr'
                   AND b.lifecycle_status='ENDED' AND b.capture_status='COMPLETED'
                   AND s.observed_at < b.ended_at AND b.ended_at<now()-interval '65 minutes'
                   AND b.last_caption_received_at<=p.updated_at AND p.updated_at>=b.ended_at
                   AND p.status='COMPLETED' AND p.total_utterances>0
                   AND p.processed_utterances=p.total_utterances
                   AND NOT EXISTS (
                     SELECT 1 FROM watch_sessions ws JOIN watch_topic_episodes e ON e.session_id=ws.id
                     WHERE ws.broadcast_id=b.id AND e.status IN ('OPEN','WAITING'))))),
       COALESCE((SELECT max(event_cursor) FROM transcript_segment_revisions),0)
        - (SELECT event_cursor FROM watch_worker_state WHERE worker_name='watch-alerts')
"""


def run(*args: str, data: str | None = None, timeout: int = 15) -> str:
    # Keep docker environment and stderr private, including failures.
    result = subprocess.run(args, input=data, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(args[0] + " failed")
    return result.stdout.strip()


def atomic(path: Path, body: str, mode: int = 0o600) -> None:
    temp = path.with_suffix(".new")
    temp.write_text(body + "\n", encoding="utf8")
    temp.chmod(mode)
    temp.replace(path)


def store(state: dict) -> None:
    atomic(worker_files(state["role"]) if "role" in state else STATE, json.dumps(state))


def modes(value: str) -> None:
    atomic(CONTROL, value, 0o644)


def system(unit: str, prop: str) -> str:
    return run("systemctl", "show", unit, "-p", prop, "--value")


def sql_check(query: str) -> str:
    return run("docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=2000",
               DB, "sh", "-ec", 'exec psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
               "check", query)


def database() -> tuple[int, int, int]:
    a, b, c = sql_check(SQL).split("|")
    return int(a), int(b), int(c)


def source_idle(snapshot: dict, now: float) -> bool:
    age = now - datetime.fromisoformat(snapshot["checked_at"]).timestamp()
    assembly, executive = snapshot["assembly"], snapshot["executive"]
    if (not 0 <= age <= 120 or assembly.get("source_status") != "OFFICIAL"
            or executive.get("source_status") != "OFFICIAL" or executive.get("is_live") is not False
            or assembly.get("live_count") != 0 or not assembly.get("items")):
        return False
    for item in assembly["items"]:
        status = "".join(str(item.get("status_text") or "").split())
        ended = any(word in status for word in ("종료", "산회", "폐회", "취소"))
        if item.get("is_live") is not False or (not ended and any(word in status for word in
                ("정회", "계속예정", "재개예정", "속개예정"))):
            return False
    return True


def quiet(path: Path) -> bool:
    return source_idle(json.loads(path.read_text()), time.time()) and database()==(0,0,0)


def idle_window(state: dict, now: float, clear: bool) -> bool:
    last = state.get("last", 0)
    state["last"] = now
    if not clear or now < last or now-last > 150:
        state.pop("since", None)
    if not clear:
        return False
    return now-state.setdefault("since", now) >= IDLE_SECONDS


def retry_due(now: float, last: float, daily: str, status: str, stamps: list[str]) -> bool:
    if daily != "failed" or status != "75" or now-last < 1800:
        return False
    today = datetime.fromtimestamp(now, KST)
    # Never collide with the scheduled 02:15 job.
    if today.hour == 2 and today.minute < 25:
        return False
    for stamp in stamps:
        if re.fullmatch(r"daily-\d{8}T\d{6}Z",stamp):
            dt = datetime.strptime(stamp,"daily-%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            if dt.astimezone(KST).date()==today.date():
                return False
    return True


def inspect(name: str) -> dict:
    payload = run("docker","container","inspect","--format",
                  "{{.Id}} {{.Image}} {{.State.Status}} {{.RestartCount}}",name)
    ident, image, status, restarts = payload.split()
    return dict(id=ident, image=image, status=status, restarts=int(restarts))


def ids(name: str = NAME) -> dict[str,str]:
    return {r[0]:r[1] for line in run("docker","ps","-a","--no-trunc",
            "--filter","name="+name,"--format","{{.Names}} {{.ID}}").splitlines()
            if len(r:=line.split())==2}


def stage(config: dict) -> str:
    existing = ids()
    if NEXT in existing or OLD in existing or existing.get(NAME)!=config["original"]:
        raise RuntimeError("deployment changed")
    # Only inherit this worker's allowlisted settings. Nothing is written to disk.
    entries = json.loads(run("docker","inspect","-f","{{json .Config.Env}}",config['original']))
    env = [x for x in entries if x.partition("=")[0] in ALLOWED]
    if not any(x.startswith("DATABASE_URL=") for x in env) or any("\n" in x or "\r" in x for x in env):
        raise RuntimeError("watch settings unavailable")
    modes("")
    return run("docker","create","--name",NEXT,"--restart","unless-stopped",
               "--log-opt","max-size=20m","--log-opt","max-file=4",
               "--network","poc07-national-assembly","--env-file","/dev/stdin",
               "--mount",f"type=bind,src={CONTROL.parent},dst=/run/kjon-watch,readonly",
               "-w","/app","-u","appuser",config["image"],"python","-m",
               "app.ingestion.watch_worker","--interval","1",data="\n".join(env)+"\n",timeout=45)


FOLLOWUPS = {"meeting-brief": ("meeting_brief_worker", "60", "ontology_review.run"),
             "summary": ("summary_worker", "2", "summary.pool_schedule")}
EXTRA_MODES = ("project", "eligibility", "history")


def worker_name(role: str) -> str:
    if role not in FOLLOWUPS:
        raise ValueError("unknown follow-up worker")
    return f"poc07-national-assembly-{role}-worker"


def worker_files(role: str) -> Path:
    return ROOT / (worker_name(role) + ".json")


def load_role(role: str) -> dict:
    path = worker_files(role)
    return json.loads(path.read_text()) if path.exists() else {"role": role, "phase": "waiting"}


def target_names(config: dict) -> tuple[str, str, str]:
    if not config.get("role"):
        return NAME, NEXT, OLD
    name = worker_name(config["role"])
    return name, name+"-stage7-candidate", name+"-stage7-retained"


def stage_followup(config: dict) -> str:
    """Replicate only this pinned worker, without persisting settings in a file or log."""
    name, nxt, old = target_names(config)
    existing = ids(name)
    if nxt in existing or old in existing or existing.get(name) != config["original"]:
        raise RuntimeError("worker changed")
    role = config["role"]
    module, interval, _ = FOLLOWUPS[role]
    command = ["python", "-m", "app.ingestion." + module, "--interval", interval]
    source = str(Path(config["source"]).parents[1] / "config")
    original = json.loads(run("docker", "inspect", config["original"]))[0]
    app = original["Config"]
    host = original["HostConfig"]
    mounts = original["Mounts"]
    if (original["Image"] != config["base"] or app["Cmd"] != command or app["Entrypoint"]
            or app["User"] != "appuser" or app["WorkingDir"] != "/app"
            or host["NetworkMode"] != "poc07-national-assembly"
            or host["RestartPolicy"]["Name"] != "unless-stopped"
            or len(mounts) != 1 or mounts[0]["Type"] != "bind" or mounts[0]["RW"]
            or mounts[0]["Source"] != source or mounts[0]["Destination"] != "/app/data/config"):
        raise RuntimeError("unexpected worker configuration")
    env = app["Env"]
    if any("\n" in x or "\r" in x for x in env):
        raise RuntimeError("invalid environment")
    new = run("docker", "create", "--name", nxt, "--restart", "no",
              "--log-opt", "max-size=20m", "--log-opt", "max-file=4",
              "--network", "poc07-national-assembly", "--env-file", "/dev/stdin",
              "--mount", f"type=bind,src={source},dst=/app/data/config,readonly",
              "-w", "/app", "-u", "appuser", config["image"], *command,
              data="\n".join(env)+"\n", timeout=45)
    copied = json.loads(run("docker", "inspect", new))[0]
    if (sorted(copied["Config"]["Env"]) != sorted(env) or copied["Config"]["Cmd"] != command
            or copied["Image"] != config["image"] or copied["State"]["Status"] != "created"):
        raise RuntimeError("worker settings mismatch")
    return new


def processing_idle() -> bool:
    # Protect finalization, queued summaries and active model jobs after broadcasts.
    query = """SELECT NOT EXISTS (SELECT 1 FROM live_broadcasts
                    WHERE lifecycle_status='LIVE' OR ended_at>=now()-interval '65 minutes')
        AND NOT EXISTS (SELECT 1 FROM meeting_brief_progress
                    WHERE status<>'COMPLETED' AND updated_at>now()-interval '1 hour')
        AND NOT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory'
                    AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))"""
    return sql_check(query) == "t"


def sleeping(config: dict) -> bool:
    # Inspect wait channels only, never process arguments or model traffic.
    waits = run("docker", "exec", config["original"], "python", "-I", "-B", "-c",
                "from pathlib import Path; print(*[p.read_text() for p in "
                "sorted(Path('/proc/1/task').glob('*/wchan'),key=lambda p:int(p.parent.name))])").split()
    if not waits or any(w not in ("hrtimer_nanosleep", "futex_wait_queue", "futex_wait_queue_me") for w in waits):
        return False
    if config["role"] == "meeting-brief":
        return waits[0] == "hrtimer_nanosleep"
    return waits.count("hrtimer_nanosleep") >= 2


def followup_health(config: dict, state: dict, now: float) -> None:
    name, _, _ = target_names(config)
    current = inspect(name)
    if current["id"] != state["candidate"]:
        state["phase"] = "superseded"
    elif current["status"] != "running" or current["restarts"] > 0:
        restore(config, state)
        return
    elif state["phase"] == "baseline":
        events = []
        for line in run("docker", "logs", "--tail", "300", state["candidate"]).splitlines():
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    events.append(item.get("event"))
            except ValueError:
                continue
        seen = FOLLOWUPS[config["role"]][2] in events
        age = now - state["started"]
        if (age >= 600 and not seen) or events.count("topic_structure.error") >= 2 or events.count("summary.pool_deferred") >= 3:
            restore(config, state)
            return
        if seen and age >= 300:
            state["phase"] = "verified"
    store(state)


def maintain_followups(config: dict, now: float) -> None:
    for role, pinned in config.get("workers", {}).items():
        entry = {**pinned, "role": role, "source": config["source"]}
        state = load_role(role)
        if state["phase"] in ("switching", "restoring"):
            restore(entry, state)
        elif state["phase"] == "baseline":
            followup_health(entry, state, now)


def next_followup(config: dict) -> None:
    for role in FOLLOWUPS:
        if role not in config.get("workers", {}):
            return
        entry = {**config["workers"][role], "role": role, "source": config["source"]}
        state = load_role(role)
        if state["phase"] == "verified":
            current = inspect(worker_name(role))
            if current["id"] != state["candidate"] or current["status"] != "running" or current["restarts"]:
                return
            continue
        if state["phase"] != "waiting" or not processing_idle() or not quiet(Path(config["source"])):
            return
        if "candidate" not in state:
            state["candidate"] = stage_followup(entry)
            store(state)
        switch(entry, state)
        return


def advance_modes(state: dict, beat: dict, now: float) -> None:
    index = state.get("step", 0)
    current = ["boundaries", "matches", *EXTRA_MODES[:index]]
    if beat.get("modes") != sorted(current):
        state.pop("settled", None)
        return
    if now - state["started"] < 180:
        return
    if index == len(EXTRA_MODES):
        state["settled"] = True
        return
    modes(" ".join([*current, EXTRA_MODES[index]]))
    state.update(step=index+1, started=now)


def restore(config: dict, state: dict) -> None:
    name, nxt, retained = target_names(config)
    if not config.get("role"):
        modes("")
    present = ids(name)
    old, new = config["original"], state["candidate"]
    if old not in (present.get(retained),present.get(name)) or present.get(name) not in (None,old,new):
        raise RuntimeError("cannot replace an unrelated worker")
    state["phase"]="restoring"
    store(state)
    if present.get(name)==new:
        run("docker","stop","-t","15",new,timeout=35)
        run("docker","rename",new,nxt)
    if present.get(retained)==old:
        run("docker","rename",old,name)
    if inspect(old)["status"]!="running":
        run("docker","start",old,timeout=35)
    state["phase"]="restored"
    store(state)


def switch(config: dict, state: dict) -> None:
    name, nxt, retained = target_names(config)
    old, new = config["original"], state["candidate"]
    if (inspect(name)["id"]!=old or inspect(name)["status"]!="running" or
            inspect(nxt)["id"]!=new or inspect(new)["image"]!=config["image"]):
        raise RuntimeError("unexpected worker")
    if config.get("role") and (not processing_idle() or not sleeping(config)):
        return
    if not quiet(Path(config["source"])):
        return
    if config.get("role") and not sleeping(config):
        return
    state["phase"]="switching"
    store(state)
    try:
        run("docker","stop","-t","15",old,timeout=35)
        run("docker","rename",old,retained)
        if not quiet(Path(config["source"])):
            restore(config,state)
            return
        run("docker","rename",new,name)
        run("docker","start",new,timeout=35)
        if config.get("role"):
            run("docker","update","--restart","unless-stopped",new)
        state.update(phase="baseline", started=time.time(), strikes=0)
        store(state)
    except Exception:
        restore(config,state)
        raise

def monitor(config: dict, state: dict, now: float, idle: bool, lag: int) -> None:
    current = inspect(NAME)
    if current["id"]!=state["candidate"]:
        state.update(phase="superseded")
        store(state)
        return
    if current["status"]!="running" or current["restarts"]>0:
        restore(config,state)
        return
    try:
        beat = json.loads(run("docker","exec",NAME,"cat","/tmp/kjon-watch-health.json"))
        good = bool(beat["ok"]) and not beat["disabled"] and -5<=now-beat["time"]<100
    except (RuntimeError, KeyError, ValueError, subprocess.TimeoutExpired):
        beat, good = {},False
    state["strikes"] = 0 if good else state.get("strikes",0)+1
    state["lag_polls"] = state.get("lag_polls",0)+1 if lag>200 else 0
    state["counts"] = beat.get("counts",{})
    if beat.get("disabled") or state["strikes"]>=2 or state["lag_polls"]>=3:
        modes("")
        if idle or (not good and not beat):
            restore(config,state)
        else:
            state.update(phase="fallback")
        return
    if not idle or not good:
        state.pop("settled", None)
        return
    phase = state["phase"]
    if phase=="fallback":
        restore(config,state)
    elif phase=="baseline" and now-state["started"]>=180 and not beat["modes"]:
        modes("boundaries")
        state.update(phase="boundaries", started=now)
    elif (phase=="boundaries" and now-state["started"]>=300
          and beat["modes"]==["boundaries"] and state["counts"].get("unchanged_ends",0)>0):
        modes("boundaries matches")
        state.update(phase="enabled", started=now)
    elif phase == "enabled" and config.get("workers") and now <= config["expires"]:
        advance_modes(state, beat, now)


def tick(config: dict, state: dict) -> None:
    now = time.time()
    phase = state.get("phase", "waiting")
    if phase in ("switching","restoring"):
        restore(config,state)
        return
    maintain_followups(config, now)
    source = Path(config["source"])
    active, recent, lag = database()
    idle = idle_window(state,now,not active and not recent and not lag and
                       source_idle(json.loads(source.read_text()),now))
    if phase in ("baseline","boundaries","enabled","fallback"):
        monitor(config,state,now,idle,lag)
    store(state)
    # A long live meeting must not starve the daily archive. This never
    # relaxes the idle, source or lag gates used to replace a worker.
    if not idle and (not active or recent or not 0 <= lag <= 20):
        return
    daily = system(SERVICE,"ActiveState")
    if daily not in ("inactive","failed"):
        return
    if retry_due(now,state.get("last_retry",0),daily,system(SERVICE,"ExecMainStatus"),
                 [p.name for p in BACKUPS.glob("daily-*") if p.is_dir()]):
        allowed = (quiet(source) if idle else
                   run("/usr/bin/python3", "-I", "-B", "/usr/local/sbin/poc07-backup-window") == "ready")
        if allowed and system("poc07-core-daily.timer","ActiveState")=="active":
            state["last_retry"]=now
            store(state)
            run("systemctl","start","--no-block",SERVICE)
        return
    if not idle:
        return
    follow = state.get("phase") == "enabled" and state.get("settled") and config.get("workers")
    if (phase!="waiting" and not follow) or daily=="failed" or now>config["expires"]:
        return
    # Never overlap another deployment or the archive/backup job.
    if system(config["caption_unit"],"ActiveState") != "inactive":
        return
    if system("poc07-runtime-check.service","Result")!="success":
        return
    with (BACKUPS/"backup.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if follow:
            if not state.get("finished"):
                next_followup(config)
                state["finished"] = all(load_role(role)["phase"] == "verified" for role in FOLLOWUPS)
                store(state)
            return
        if "candidate" not in state:
            state["candidate"]=stage(config)
            store(state)
        switch(config,state)


def main() -> None:
    config=json.loads(CONFIG.read_text())
    with (ROOT/"lock").open("a") as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=json.loads(STATE.read_text()) if STATE.exists() else {"phase":"waiting"}
        if len(sys.argv) == 3 and sys.argv[1] == "rollback" and sys.argv[2] in FOLLOWUPS:
            role = sys.argv[2]
            entry = {**config["workers"][role], "role": role, "source": config["source"]}
            state = load_role(role)
            if state["phase"] == "waiting":
                state.update(phase="canceled")
                store(state)
            elif state["phase"] not in ("restored", "superseded", "canceled"):
                restore(entry, state)
        elif sys.argv[1:]==["rollback"]:
            if state["phase"]=="waiting":
                state.update(phase="canceled")
                store(state)
            elif state["phase"] not in ("restored","superseded","canceled"):
                restore(config,state)
        elif sys.argv[1:]==["tick"]:
            tick(config,state)
        else:
            raise ValueError("tick or rollback")
        print(json.dumps(state,sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("watch release guarded stop",type(exc).__name__,file=sys.stderr)
        sys.exit(1)
