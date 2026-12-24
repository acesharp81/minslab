"""Fake clock and fake containers only. Never call a system manager from a test."""
import importlib.util
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest import TestCase, mock

script = Path(__file__).resolve().parents[2]/"scripts"/"guarded_watch.py"
spec = importlib.util.spec_from_file_location("guarded_watch", script)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class GuardTests(TestCase):
    def setUp(self):
        self.clock = datetime(2026,12,23,0,0,tzinfo=timezone.utc).timestamp()
        self.sample = dict(checked_at=datetime.fromtimestamp(self.clock,timezone.utc).isoformat(),
            assembly=dict(source_status="OFFICIAL",live_count=0,items=[dict(status_text="종료",is_live=False)]),
            executive=dict(source_status="OFFICIAL",is_live=False))

    def test_unknown_live_recess_block(self):
        self.assertTrue(guard.source_idle(self.sample,self.clock))
        self.assertFalse(guard.source_idle(self.sample,self.clock+121))
        for status in ["정회", "속개 예정", "계속예정","재개 예정"]:
            self.sample["assembly"]["items"][0]["status_text"]=status
            self.assertFalse(guard.source_idle(self.sample,self.clock))
        self.sample["assembly"]["items"][0]["status_text"]="종료"
        self.sample["executive"]["is_live"]=None
        self.assertFalse(guard.source_idle(self.sample,self.clock))

    def test_gap_restarts_idle_timer(self):
        state={}
        for sec in range(0,600,60):
            self.assertFalse(guard.idle_window(state,self.clock+sec,True))
        self.assertTrue(guard.idle_window(state,self.clock+600,True))
        self.assertFalse(guard.idle_window(state,self.clock+660,False))
        self.assertFalse(guard.idle_window(state,self.clock+720,True))
        self.assertFalse(guard.idle_window(state,self.clock+1500,True))

    def test_only_temporary_failure_once_per_korean_day(self):
        due=guard.retry_due
        self.assertTrue(due(self.clock,0,"failed","75",["daily-20261221T172126Z"]))
        self.assertFalse(due(self.clock,0,"failed","75",["daily-20261222T172126Z"]))
        self.assertFalse(due(self.clock,self.clock-1799,"failed","75",[]))
        self.assertFalse(due(self.clock,0,"failed","1",[]))
        self.assertFalse(due(self.clock,0,"inactive","0",[]))

    def test_one_switch_at_a_time(self):
        with mock.patch.object(guard,"store"),mock.patch.object(guard,"modes") as modes, \
             mock.patch.object(guard,"run") as run, mock.patch.object(guard,"inspect") as inspect:
            inspect.return_value=dict(id='new',status='running',restarts=0)
            state=dict(phase="baseline",started=0,candidate="new")
            beat=dict(ok=True,time=self.clock,disabled=False,modes=[],counts={})
            run.return_value=json.dumps(beat)
            guard.monitor({},state,self.clock,False,0)
            modes.assert_not_called()
            guard.monitor({},state,self.clock,True,0)
            modes.assert_called_once_with("boundaries")
            beat.update(time=self.clock+360,modes=['boundaries'],counts={'unchanged_ends':3})
            run.return_value=json.dumps(beat)
            guard.monitor({},state,self.clock+360,True,0)
            self.assertEqual(state["phase"],"enabled")
            modes.assert_called_with("boundaries matches")
            beat.update(disabled=True)
            run.return_value=json.dumps(beat)
            guard.monitor({},state,self.clock+360,False,0)
            modes.assert_called_with("")
            self.assertEqual(state["phase"],"fallback")

    def test_failed_switch_restores_predecessor_without_two_writers(self):
        with mock.patch.object(guard,"store"),mock.patch.object(guard,"modes"), \
             mock.patch.object(guard,"run") as run,mock.patch.object(guard,"ids") as ids, \
             mock.patch.object(guard,"quiet",return_value=True),mock.patch.object(guard,"inspect") as inspect:
            names={guard.NAME:"old",guard.NEXT:"new"}
            alive={"old"}
            def info(ident):
                ident=names.get(ident,ident)
                return dict(id=ident,status="running" if ident in alive else "stopped",image="v2")
            def docker(cmd,op, *a, **kwargs):
                self.assertEqual(cmd,"docker")
                if op=="rename":
                    del names[next(n for n,v in names.items() if v==a[0])]
                    names[a[1]]=a[0]
                if op=="stop":
                    alive.discard(a[-1])
                if op=="start":
                    self.assertFalse(alive)
                    if a[-1]=="new":
                        raise RuntimeError("simulated")
                    alive.add(a[-1])
            run.side_effect=docker
            inspect.side_effect=info
            ids.side_effect=lambda name:dict(names)
            state=dict(phase="waiting",candidate="new")
            with self.assertRaises(RuntimeError):
                guard.switch(dict(original="old",source="unused",image="v2"),state)
            self.assertEqual(names[guard.NAME],"old")
            self.assertEqual(alive,{"old"})
            self.assertEqual(state["phase"],"restored")

    def test_resumption_during_switch_restarts_only_original(self):
        state = dict(phase="waiting", candidate="new")
        def inspect(name):
            return dict(id="old" if name == guard.NAME else "new", status="running", image="v2")
        with mock.patch.object(guard, "inspect", side_effect=inspect), \
             mock.patch.object(guard, "quiet", side_effect=[True, False]), \
             mock.patch.object(guard, "store"), mock.patch.object(guard, "run") as docker, \
             mock.patch.object(guard, "restore") as restore:
            config = dict(source="unused", image="v2", original="old")
            guard.switch(config, state)
            restore.assert_called_once_with(config, state)
            self.assertEqual([c.args[1] for c in docker.call_args_list], ["stop", "rename"])

    def test_deferred_backup_precedes_switch_and_requires_fresh_idle(self):
        config = dict(source="unused", expires=self.clock+3600)
        state = dict(phase="waiting", since=self.clock-601, last=self.clock-60)
        def system(unit, prop):
            if unit == guard.SERVICE:
                return "failed" if prop == "ActiveState" else "75"
            return "active"
        with mock.patch.object(guard.time, "time", return_value=self.clock), \
             mock.patch.object(guard, "system", side_effect=system), \
             mock.patch.object(guard, "database", return_value=(0, 0, 0)), \
             mock.patch.object(guard, "store"), mock.patch.object(guard, "run") as command, \
             mock.patch.object(guard.Path, "read_text", return_value=json.dumps(self.sample)), \
             mock.patch.object(guard.Path, "glob", return_value=[]), \
             mock.patch.object(guard, "quiet", side_effect=[False, True]), \
             mock.patch.object(guard, "stage") as stage:
            guard.tick(config, state)
            command.assert_not_called()
            guard.tick(config, state)
            guard.tick(config, state)
            command.assert_called_once_with("systemctl", "start", "--no-block", guard.SERVICE)
            stage.assert_not_called()
            self.assertEqual(state["phase"], "waiting")

    def test_sustained_backlog_disables_optimization_while_live(self):
        state = dict(phase="enabled", candidate="new")
        beat = dict(ok=True, disabled=False, time=self.clock, modes=["boundaries","matches"])
        with mock.patch.object(guard, "inspect", return_value=dict(id="new", status="running", restarts=0)), \
             mock.patch.object(guard, "run", return_value=json.dumps(beat)), \
             mock.patch.object(guard, "modes") as modes, mock.patch.object(guard, "restore") as restore:
            for lag in [210, 210, 5, 210, 210]:
                guard.monitor({}, state, self.clock, False, lag)
            modes.assert_not_called()
            guard.monitor({}, state, self.clock, False, 210)
            modes.assert_called_once_with("")
            self.assertEqual(state["phase"], "fallback")
            restore.assert_not_called()


    def test_extra_modes_only_after_observed_previous_step(self):
        state = dict(started=0)
        beat = dict(modes=[])
        with mock.patch.object(guard, "modes") as write:
            guard.advance_modes(state, beat, 200)
            write.assert_not_called()
            for index, mode in enumerate(("project", "eligibility", "history")):
                previous = ["boundaries", "matches", *guard.EXTRA_MODES[:index]]
                beat["modes"] = sorted(previous)
                guard.advance_modes(state, beat, state["started"]+179)
                self.assertEqual(write.call_count, index)
                guard.advance_modes(state, beat, state["started"]+180)
                write.assert_called_with(" ".join([*previous, mode]))
                self.assertNotIn("settled", state)
            beat["modes"] = sorted([*previous, mode])
            guard.advance_modes(state, beat, state["started"]+181)
            self.assertTrue(state["settled"])

    def test_worker_activation_requires_quiet_and_verified_previous_role(self):
        config = dict(source="source", workers={k: dict(original=k) for k in guard.FOLLOWUPS})
        states = {role: dict(phase="waiting", role=role) for role in guard.FOLLOWUPS}
        with mock.patch.object(guard, "load_role", side_effect=states.get), \
             mock.patch.object(guard, "processing_idle", side_effect=[False, True, True]), \
             mock.patch.object(guard, "store"), mock.patch.object(guard, "quiet", return_value=True), \
             mock.patch.object(guard, "stage_followup", return_value="fresh"), \
             mock.patch.object(guard, "switch") as change, \
             mock.patch.object(guard, "inspect", return_value=dict(id="fresh", status="running", restarts=0)):
            guard.next_followup(config)
            change.assert_not_called()
            guard.next_followup(config)
            self.assertEqual(change.call_args.args[0]["role"], "meeting-brief")
            states["meeting-brief"]["phase"] = "baseline"
            guard.next_followup(config)
            self.assertEqual(change.call_count, 1)
            states["meeting-brief"]["phase"] = "verified"
            guard.next_followup(config)
            self.assertEqual(change.call_args.args[0]["role"], "summary")

    def test_new_work_arriving_before_stop_cancels_change(self):
        config = dict(role="summary", source="source", original="old", image="image")
        state = dict(role="summary", phase="waiting", candidate="new")
        name = guard.worker_name("summary")
        def inspect(value):
            return dict(id="old" if value == name else "new", image="image", status="running")
        with mock.patch.object(guard, "inspect", side_effect=inspect), \
             mock.patch.object(guard, "processing_idle", return_value=True), \
             mock.patch.object(guard, "sleeping", side_effect=[True, False]), \
             mock.patch.object(guard, "quiet", return_value=True), mock.patch.object(guard, "run") as run:
            guard.switch(config, state)
            self.assertEqual(state["phase"], "waiting")
            run.assert_not_called()

    def test_worker_rollback_keeps_watch_flags_and_uses_own_predecessor(self):
        config = dict(role="summary", original="old")
        state = dict(role="summary", candidate="new")
        name, nxt, retained = guard.target_names(config)
        with mock.patch.object(guard, "ids", return_value={retained:"old", name:"new"}), \
             mock.patch.object(guard, "store"), mock.patch.object(guard, "run") as run, \
             mock.patch.object(guard, "modes") as modes, \
             mock.patch.object(guard, "inspect", return_value=dict(status="exited")):
            guard.restore(config,state)
            self.assertEqual(state["phase"], "restored")
            self.assertEqual(run.call_args_list[1].args, ("docker", "rename", "new", nxt))
            self.assertEqual(run.call_args_list[2].args, ("docker", "rename", "old", name))
            self.assertEqual(run.call_args_list[3].args, ("docker", "start", "old"))
            modes.assert_not_called()

    def test_worker_only_verified_after_log_evidence(self):
        config = dict(role="meeting-brief")
        state = dict(role="meeting-brief", phase="baseline", candidate="new", started=0)
        with mock.patch.object(guard, "run", side_effect=["", '{"event":"ontology_review.run"}', ""]), \
             mock.patch.object(guard, "store"), mock.patch.object(guard, "restore") as restore, \
             mock.patch.object(guard, "inspect", return_value=dict(id="new", status="running", restarts=0)):
            guard.followup_health(config, state, 320)
            self.assertEqual(state["phase"], "baseline")
            guard.followup_health(config, state, 390)
            self.assertEqual(state["phase"], "verified")
            state["phase"]="baseline"
            guard.followup_health(config, state, 610)
            restore.assert_called_once()
