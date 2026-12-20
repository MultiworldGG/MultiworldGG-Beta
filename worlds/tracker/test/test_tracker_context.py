"""TrackerGameContext generation timing and the Players-folder yaml scan."""

import logging
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock


def _world_types(world_cls):
    from worlds import AutoWorld
    return mock.patch.dict(AutoWorld.AutoWorldRegister.world_types, {"FakeGame": world_cls})


def _write(folder: str, name: str, text: str) -> str:
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class TestStartupGeneration(unittest.TestCase):
    def test_world_client_startup_call_never_generates(self):
        from worlds.tracker.TrackerClient import TrackerGameContext
        calls = []
        ctx = SimpleNamespace(game="FakeGame", tracker_core=SimpleNamespace(run_generator=lambda *a: calls.append(a)))
        TrackerGameContext.run_generator(ctx)
        self.assertEqual(calls, [])


class TestConnectedGeneration(unittest.TestCase):
    def _connect(self, world_cls) -> list:
        from worlds.tracker.TrackerClient import TrackerGameContext
        calls = []
        core = SimpleNamespace(
            launch_multiworld=None,
            tracker_disabled=True,
            set_slot_params=lambda *a: None,
            run_generator=lambda *a: calls.append("run_generator"),
            initalize_tracker_core=lambda *a: calls.append("initalize_tracker_core"),
        )
        ctx = SimpleNamespace(game=None, slot=3, team=0, checksums={"FakeGame": "sum"},
                              tracker_core=core, log_to_tab=lambda *a: None)
        args = {"slot": 3, "slot_info": {"3": ("me", "FakeGame")}, "slot_data": {}}
        with _world_types(world_cls):
            TrackerGameContext.on_package(ctx, "Connected", args)
        return calls

    def test_yamlless_world_skips_the_yaml_generation(self):
        class YamlLess:
            ut_can_gen_without_yaml = True

            @staticmethod
            def get_data_package_data():
                return {"checksum": "sum"}

        self.assertEqual(self._connect(YamlLess), ["initalize_tracker_core"])

    def test_world_needing_a_yaml_generates_first(self):
        class NeedsYaml:
            @staticmethod
            def get_data_package_data():
                return {"checksum": "sum"}

        self.assertEqual(self._connect(NeedsYaml), ["run_generator", "initalize_tracker_core"])


class TestPlayerYamlScan(unittest.TestCase):
    def setUp(self):
        from worlds.tracker import TrackerCore
        self.find = TrackerCore.find_player_yaml
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def test_only_the_slots_document_is_picked_from_a_mixed_folder(self):
        _write(self.folder, "Deliladice.yaml", "name: Deliladice\ngame: Yacht Dice\n")
        _write(self.folder, "DelilahTTPR.yaml", "name: DelilahTTPR\ngame: A Link to the Past\n")
        _write(self.folder, "FoxyDelilah.yml", "name: FoxyDelilah\ngame: TUNIC\n")
        found = self.find(self.folder, "DelilahTTPR", "A Link to the Past")
        self.assertEqual(found.path.name, "DelilahTTPR.yaml")
        self.assertEqual(found.doc["game"], "A Link to the Past")
        self.assertIsNone(self.find(self.folder, "DelilahTTPR", "TUNIC"))

    def test_unreadable_yaml_does_not_abort_the_scan(self):
        _write(self.folder, "broken.yaml", "name: [unterminated\n")
        _write(self.folder, "me.yaml", "name: me\ngame: G\n")
        self.assertEqual(self.find(self.folder, "me", "G").path.name, "me.yaml")

    def test_placeholder_names_unnamed_docs_weighted_games_and_truncation_match(self):
        _write(self.folder, "bulk.yaml", "name: Player{number}\ngame:\n  G: 1\n  H: 1\nquantity: 4\n")
        _write(self.folder, "stem.yaml", "game: G\n")
        _write(self.folder, "long.yaml", "name: DelilahTTPRVeryLongName\ngame: G\n")
        self.assertEqual(self.find(self.folder, "Player3", "G").path.name, "bulk.yaml")
        self.assertEqual(self.find(self.folder, "Player3", "H").path.name, "bulk.yaml")
        self.assertEqual(self.find(self.folder, "stem", "G").path.name, "stem.yaml")
        self.assertEqual(self.find(self.folder, "DelilahTTPRVeryL", "G").path.name, "long.yaml")
        self.assertIsNone(self.find(self.folder, "Player3", "Other"))
        self.assertIsNone(self.find(self.folder, "Nobody", "G"))

    def test_multi_document_file_yields_the_matching_document(self):
        _write(self.folder, "pair.yaml", "name: first\ngame: G\n---\nname: second\ngame: G\n")
        self.assertEqual(self.find(self.folder, "second", "G").doc["name"], "second")

    def test_missing_empty_or_unset_folder_finds_nothing(self):
        _write(self.folder, "notes.txt", "")
        self.assertIsNone(self.find(self.folder, "me", "G"))
        self.assertIsNone(self.find(os.path.join(self.folder, "missing"), "me", "G"))
        self.assertIsNone(self.find("", "me", "G"))
        self.assertIsNone(self.find(None, "me", "G"))


class TestStagePlayerYaml(unittest.TestCase):
    def setUp(self):
        from worlds.tracker import TrackerCore
        self.mod = TrackerCore
        self.folder = tempfile.mkdtemp()
        self.cache = tempfile.mkdtemp()
        for folder in (self.folder, self.cache):
            self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.core = TrackerCore.TrackerCore(logging.getLogger("test"), False, False)
        self.core.set_slot_params("G", 1, "me", 0)
        patcher = mock.patch.object(TrackerCore, "cache_path", lambda *parts: os.path.join(self.cache, *parts))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _staged(self, staged_dir: str) -> tuple[str, dict]:
        from Utils import parse_yaml
        files = os.listdir(staged_dir)
        self.assertEqual(len(files), 1)
        with open(os.path.join(staged_dir, files[0]), encoding="utf-8") as f:
            return files[0], parse_yaml(f)

    def _log_labels(self) -> list[str]:
        return [line.location_label for lines in self.core.log_lines.values() for line in lines]

    def test_matching_folder_yaml_is_staged_alone_without_a_prompt(self):
        _write(self.folder, "other.yaml", "name: other\ngame: G\n")
        _write(self.folder, "me.yaml", "name: Me{NUMBER}\ngame:\n  G: 1\n  H: 1\nquantity: 2\nG:\n  opt: 1\n")
        with mock.patch.object(self.mod, "open_filename", side_effect=AssertionError("prompted")):
            staged = self.core._stage_player_yaml(self.folder)
        name, doc = self._staged(staged)
        self.assertEqual(name, "me.yaml")
        self.assertEqual(doc, {"name": "me", "game": "G", "G": {"opt": 1}})

    def test_no_match_prompts_for_a_file_and_pins_the_slot(self):
        picked = _write(self.cache, "Someone.yaml", "name: Someone\ngame: G\nG:\n  opt: 2\n")
        with mock.patch.object(self.mod, "open_filename", return_value=picked) as prompt:
            staged = self.core._stage_player_yaml(os.path.join(self.folder, "missing"))
        prompt.assert_called_once()
        self.assertEqual(prompt.call_args.kwargs["suggest"], "")
        name, doc = self._staged(staged)
        self.assertEqual(name, "Someone.yaml")
        self.assertEqual(doc, {"name": "me", "game": "G", "G": {"opt": 2}})

    def test_prompt_opens_inside_an_existing_players_folder(self):
        with mock.patch.object(self.mod, "open_filename", return_value="") as prompt:
            self.core._stage_player_yaml(self.folder)
        self.assertEqual(prompt.call_args.kwargs["suggest"], os.path.join(self.folder, ""))

    def test_cancelled_prompt_stops_generation(self):
        with mock.patch.object(self.mod, "open_filename", return_value=""):
            self.assertIsNone(self.core._stage_player_yaml(self.folder))
        self.assertTrue(any("No YAML selected" in label for label in self._log_labels()))

    def test_picked_multi_document_file_without_the_slot_stops_generation(self):
        picked = _write(self.cache, "pair.yaml", "name: a\ngame: G\n---\nname: b\ngame: G\n")
        with mock.patch.object(self.mod, "open_filename", return_value=picked):
            self.assertIsNone(self.core._stage_player_yaml(self.folder))
        self.assertTrue(any("No document in pair.yaml" in label for label in self._log_labels()))

    def test_restaging_replaces_the_previous_pick(self):
        _write(self.folder, "me.yaml", "name: me\ngame: G\n")
        first = self.core._stage_player_yaml(self.folder)
        self.core.set_slot_params("G", 2, "you", 0)
        _write(self.folder, "you.yaml", "name: you\ngame: G\n")
        second = self.core._stage_player_yaml(self.folder)
        self.assertEqual(first, second)
        self.assertEqual(self._staged(second)[0], "you.yaml")


class TestPlayerYamlScanOrder(unittest.TestCase):
    """Parsing dominates the scan: files mentioning the slot are parsed first, the rest only
    when none of them match."""

    def setUp(self):
        from worlds.tracker import TrackerCore
        self.mod = TrackerCore
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.parsed = []
        parse = TrackerCore.parse_player_yaml_docs

        def recording_parse(path, text):
            self.parsed.append(path.name)
            return parse(path, text)

        patcher = mock.patch.object(TrackerCore, "parse_player_yaml_docs", recording_parse)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_files_mentioning_the_slot_are_parsed_first(self):
        _write(self.folder, "a.yaml", "name: a\ngame: G\n")
        _write(self.folder, "b.yaml", "name: b\ngame: G\n")
        _write(self.folder, "zed.yaml", "name: Me\ngame: G\n")
        self.assertEqual(self.mod.find_player_yaml(self.folder, "me", "G").path.name, "zed.yaml")
        self.assertEqual(self.parsed, ["zed.yaml"])

    def test_every_file_is_parsed_when_no_mention_matches(self):
        _write(self.folder, "bulk.yaml", "name: Player{number}\ngame: G\n")
        _write(self.folder, "notes.yaml", "# about Player3\nname: other\ngame: G\n")
        self.assertEqual(self.mod.find_player_yaml(self.folder, "Player3", "G").path.name, "bulk.yaml")
        self.assertEqual(self.parsed, ["notes.yaml", "bulk.yaml"])


class TestPrepareGeneration(unittest.IsolatedAsyncioTestCase):
    """The narrated prelude to run_generator: scan off the loop thread, stage, report each step."""

    def setUp(self):
        import sys
        from worlds.tracker import TrackerCore
        self.mod = TrackerCore
        self.folder = tempfile.mkdtemp()
        self.cache = tempfile.mkdtemp()
        for folder in (self.folder, self.cache):
            self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        argv = sys.argv.copy()
        self.addCleanup(lambda: setattr(sys, "argv", argv))
        self.core = TrackerCore.TrackerCore(logging.getLogger("test"), False, False)
        self.core.set_slot_params("G", 1, "me", 0)
        self.core._players_folder = lambda: self.folder
        self.statuses = []
        patcher = mock.patch.object(TrackerCore, "cache_path", lambda *parts: os.path.join(self.cache, *parts))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def report(self, message):
        self.statuses.append(message)

    async def test_folder_match_is_staged_and_each_step_reported(self):
        _write(self.folder, "me.yaml", "name: me\ngame: G\nG:\n  opt: 1\n")
        with mock.patch.object(self.mod, "open_filename", side_effect=AssertionError("prompted")):
            await self.core.prepare_generation(type("NeedsYaml", (), {}), self.report)
        self.assertEqual(self.statuses, [f"Searching {self.folder} for me's yaml...", "Generating G logic..."])
        self.assertEqual(os.listdir(self.core.player_folder_override), ["me.yaml"])
        self.assertFalse(self.core.player_yaml_declined)

    async def test_declined_prompt_stops_generation_without_a_second_prompt(self):
        with mock.patch.object(self.mod, "open_filename", return_value="") as prompt:
            await self.core.prepare_generation(type("NeedsYaml", (), {}), self.report)
        prompt.assert_called_once()
        self.assertEqual(prompt.call_args.kwargs["suggest"], os.path.join(self.folder, ""))
        self.assertEqual(self.statuses, [f"Searching {self.folder} for me's yaml...",
                                         f"No yaml for me in {self.folder}; choose one in the file dialog..."])
        self.assertTrue(self.core.player_yaml_declined)
        self.assertIsNone(self.core.player_folder_override)
        with mock.patch.object(self.mod, "open_filename") as prompt, mock.patch.object(self.mod, "GMain") as generate:
            self.core.run_generator(None, None)
        prompt.assert_not_called()
        generate.assert_not_called()

    async def test_yamlless_world_only_announces_generation(self):
        await self.core.prepare_generation(type("YamlLess", (), {"ut_can_gen_without_yaml": True}), self.report)
        self.assertEqual(self.statuses, ["Generating G logic..."])
        self.assertIsNone(self.core.player_folder_override)

    async def test_disabled_world_is_quiet_and_no_frontend_is_fine(self):
        await self.core.prepare_generation(type("Disabled", (), {"disable_ut": True}), self.report)
        self.assertEqual(self.statuses, [])
        _write(self.folder, "me.yaml", "name: me\ngame: G\n")
        await self.core.prepare_generation(type("NeedsYaml", (), {}))
        self.assertEqual(os.listdir(self.core.player_folder_override), ["me.yaml"])


class TestBeforePackage(unittest.IsolatedAsyncioTestCase):
    """TrackerGameContext stages and narrates before on_package; other packets and unknown
    worlds are skipped."""

    def _ctx(self, ui=None):
        from worlds.tracker.TrackerClient import TrackerGameContext
        ctx = TrackerGameContext.__new__(TrackerGameContext)
        ctx.slot, ctx.team, ctx.ui, ctx.calls = 3, 0, ui, []
        ctx.tracker_core = SimpleNamespace(
            set_slot_params=lambda *a: ctx.calls.append(("slot", a)),
            prepare_generation=mock.AsyncMock(side_effect=lambda cls, report: ctx.calls.append(("prepare", cls, report))))
        return ctx

    async def test_connected_stages_with_the_frontend_status_hook(self):
        class World:
            pass

        async def show(message):
            pass

        ctx = self._ctx(ui=SimpleNamespace(show_loading_status=show))
        with _world_types(World):
            await ctx.before_package("Connected", {"slot": 3, "slot_info": {"3": ("me", "FakeGame")}})
        self.assertEqual(ctx.calls, [("slot", ("FakeGame", 3, "me", 0)), ("prepare", World, show)])

    async def test_other_packets_and_unknown_worlds_are_ignored(self):
        ctx = self._ctx()
        await ctx.before_package("RoomUpdate", {})
        await ctx.before_package("Connected", {"slot": 3, "slot_info": {"3": ("me", "Nope")}})
        self.assertEqual(ctx.calls, [])


class TestRegenSlots(unittest.TestCase):
    def setUp(self):
        from worlds.tracker.TrackerCore import TrackerCore
        self.core = TrackerCore(logging.getLogger("test"), False, False)

    def _regen(self, error):
        def interpret_slot_data(_slot_data):
            raise error

        return self.core.regen_slots(SimpleNamespace(interpret_slot_data=interpret_slot_data), {})

    def test_incompatible_options_disable_the_tracker(self):
        from worlds.tracker import TrackerException
        self.core.multiworld = object()
        self.assertFalse(self._regen(TrackerException(message="bad options")))
        self.assertIsNone(self.core.multiworld)
        self.assertTrue(self.core.tracker_disabled)
        self.assertEqual(self.core.gen_error, "bad options")

    def test_world_failure_is_kept_for_faris_asked(self):
        with self.assertLogs("test", level="ERROR"):
            self.assertFalse(self._regen(RuntimeError("boom")))
        self.assertIn("boom", self.core.gen_error)
        self.assertFalse(self.core.tracker_disabled)

    def test_world_without_interpret_slot_data(self):
        self.assertFalse(self.core.regen_slots(SimpleNamespace(), {}))
        self.assertEqual(self.core.gen_error, "")


class TestHostImportFailure(unittest.TestCase):
    def test_unreadable_host_settings_are_reported_without_generating(self):
        from worlds import tracker
        from worlds.tracker.TrackerCore import HOST_FAILURE_TEXT, TrackerCore

        class Broken:
            @property
            def settings(self):
                raise RuntimeError("bad host.yaml")

        tab = []
        core = TrackerCore(logging.getLogger("test"), False, False)
        core.set_log_to_tab(lambda line, sort: tab.append(line))
        with mock.patch.object(tracker, "TrackerWorld", Broken()), self.assertLogs("test", level="ERROR") as logs:
            core.run_generator(None, None)

        self.assertTrue(core.something_has_gone_wrong)
        self.assertIn("bad host.yaml", core.gen_error)
        self.assertEqual(tab, [HOST_FAILURE_TEXT])
        self.assertEqual(logs.records[0].getMessage(), HOST_FAILURE_TEXT)
        self.assertIsNone(core.multiworld)


class TestExplainEntrance(unittest.TestCase):
    def _explain(self, entrance):
        from worlds.tracker.TrackerClient import explain
        printed = []
        entrance.parent_region = SimpleNamespace(name="Hub", entrances=[])
        regions = SimpleNamespace(location_cache={1: {}}, region_cache={1: {}}, entrance_cache={1: {"Door": entrance}})
        core = SimpleNamespace(player_id=1, get_current_world=SimpleNamespace,
                               multiworld=SimpleNamespace(regions=regions, get_entrance=lambda name, player: entrance))
        ctx = SimpleNamespace(tracker_core=core, print_json=printed.append,
                              updateTracker=lambda: SimpleNamespace(state=object(), glitches_state=None))
        with self.assertLogs("Client", level="INFO") as logs:
            explain(ctx, "Door")
        return printed, [record.getMessage() for record in logs.records]

    def test_rule_that_explains_itself_is_printed(self):
        rule = SimpleNamespace(explain_json=lambda state: [{"type": "text", "text": "needs key"}])
        printed, logged = self._explain(SimpleNamespace(access_rule=rule))
        self.assertEqual(printed, [[{"type": "text", "text": "needs key"}]])
        self.assertEqual(logged, ["Parent region (Hub)"])

    def test_default_rule(self):
        from BaseClasses import Entrance
        _, logged = self._explain(SimpleNamespace(access_rule=Entrance.access_rule))
        self.assertEqual(logged, ["Entrance has a default access rule", "Parent region (Hub)"])

    def test_rule_without_explanation(self):
        _, logged = self._explain(SimpleNamespace(access_rule=lambda state: True))
        self.assertEqual(logged, ["Entrance doesn't have a rule that supports explanation", "Parent region (Hub)"])


class TestExplainGlitches(unittest.TestCase):
    def _explain(self, entrance, glitches_state):
        from worlds.tracker.TrackerClient import explain
        printed = []
        entrance.parent_region = SimpleNamespace(name="Hub", entrances=[])
        regions = SimpleNamespace(location_cache={1: {}}, region_cache={1: {}}, entrance_cache={1: {"Door": entrance}})
        core = SimpleNamespace(player_id=1, get_current_world=SimpleNamespace,
                               multiworld=SimpleNamespace(regions=regions, get_entrance=lambda name, player: entrance))
        ctx = SimpleNamespace(tracker_core=core, print_json=printed.append,
                              updateTracker=lambda: SimpleNamespace(state="normal", glitches_state=glitches_state))
        with self.assertLogs("Client", level="INFO"):
            explain(ctx, "Door")
        return printed

    def _entrance(self, reachable):
        return SimpleNamespace(
            access_rule=SimpleNamespace(explain_json=lambda state: [{"type": "text", "text": f"via {state}"}]),
            can_reach=lambda state: state in reachable)

    def test_glitches_state_used_when_only_it_reaches(self):
        printed = self._explain(self._entrance({"glitched"}), "glitched")
        self.assertEqual(printed[-1], [{"type": "text", "text": "via glitched"}])
        self.assertEqual(printed[0][1]["text"], "Glitches:")

    def test_normal_state_kept_when_it_reaches(self):
        printed = self._explain(self._entrance({"normal", "glitched"}), "glitched")
        self.assertEqual(printed, [[{"type": "text", "text": "via normal"}]])


class TestUpdateTrackerDeferredStatuses(unittest.TestCase):
    def _statuses(self, entrance_reach, region_reach, loc_reach, connected=True):
        from worlds.tracker.TrackerClient import TrackerGameContext
        seen = {}

        class Coord:
            def __init__(self, name):
                self.name = name

            def update_status(self, name, status):
                seen[name] = status

        state, glitches = "normal", "glitched"
        entrance = SimpleNamespace(name="E", connected_region=object() if connected else None,
                                   can_reach=lambda st: st in entrance_reach)
        region = SimpleNamespace(can_reach=lambda st: st in region_reach)
        event = SimpleNamespace(name="Ev", address=None, parent_region=region,
                                can_reach=lambda st: st in loc_reach)
        world = SimpleNamespace(get_entrance=lambda name: entrance, get_locations=lambda: [event])
        ret = SimpleNamespace(state=state, glitches_state=glitches, in_logic_locations=[], glitched_locations=[],
                              events=[], hinted_locations=[], readable_locations=[], all_items={})
        core = SimpleNamespace(
            set_missing_locations=lambda *a: None, set_items_received=lambda *a: None, set_hints=lambda *a: None,
            updateTracker=lambda: ret, get_current_world=lambda: world, ignored_locations=[], player_id=1,
            locations_available=[], glitched_locations=[],
            multiworld=SimpleNamespace(regions=SimpleNamespace(entrance_cache={1: {"E": entrance}})))
        ctx = SimpleNamespace(
            disconnected_intentionally=False, missing_locations=[], tracker_items_received=[], stored_data={},
            team=0, slot=1, tracker_core=core, tracker_page=None, update_callback=None, region_callback=None,
            events_callback=None, glitches_callback=None, tracker_world=object(), ui=object(),
            server_locations=[], checked_locations=[], coord_dict={}, logical_path_entrances=[],
            deferred_dict={"E": [Coord("E")]}, ldeferred_dict={"Ev": [Coord("Ev")]},
            log_to_tab=lambda *a, **k: None, quit_after_update=False, waiting_on_entrances=False,
            _map_controller=SimpleNamespace(update_items=lambda ret: None))
        TrackerGameContext.updateTracker(ctx)
        return seen

    def test_glitch_only_reach(self):
        seen = self._statuses({"glitched"}, {"glitched"}, {"glitched"})
        self.assertEqual(seen, {"E": "glitched_passed", "Ev": "glitched_passed"})

    def test_glitch_only_unconnected_and_rule_blocked(self):
        seen = self._statuses({"glitched"}, {"glitched"}, set(), connected=False)
        self.assertEqual(seen, {"E": "glitched_passable", "Ev": "glitched_passable"})

    def test_normal_reach_wins_and_unreachable(self):
        seen = self._statuses({"normal", "glitched"}, {"normal"}, {"normal"})
        self.assertEqual(seen, {"E": "passed", "Ev": "passed"})
        seen = self._statuses(set(), set(), set())
        self.assertEqual(seen, {"E": "impassable", "Ev": "impassable"})


class TestConnectedFinishesLoading(unittest.TestCase):
    def _connect(self, ctx):
        from worlds.tracker.TrackerClient import TrackerGameContext
        TrackerGameContext.on_package(ctx, "Connected",
                                      {"slot": 3, "slot_info": {"3": ("me", "Nope")}, "slot_data": {}})

    def test_overlay_drops_even_when_the_world_is_missing(self):
        hidden = []
        ctx = SimpleNamespace(slot=3, team=0, tracker_core=SimpleNamespace(set_slot_params=lambda *a: None),
                              log_to_tab=lambda *a: None, ui=SimpleNamespace(hide_loading=lambda: hidden.append(True)))
        self._connect(ctx)
        self.assertEqual(hidden, [True])

    def test_overlay_stays_while_the_map_pack_narrates(self):
        hidden = []
        ctx = SimpleNamespace(slot=3, team=0, tracker_core=SimpleNamespace(set_slot_params=lambda *a: None),
                              log_to_tab=lambda *a: None, ui=SimpleNamespace(hide_loading=lambda: hidden.append(True)),
                              _map_activation_pending=True)
        self._connect(ctx)
        self.assertEqual(hidden, [])


if __name__ == "__main__":
    unittest.main()
