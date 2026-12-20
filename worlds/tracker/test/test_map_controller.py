"""Kivy-free tests for UTMapController (worlds/tracker/map_controller.py).

Covers the overlay's map-activation glue: tracker_world detection, command
registration, notify-key subscription, and the SetReply/Retrieved reload
path. Widget construction (build_map_view et al) is mocked out since it
requires a live Kivy app; see gui.py for that surface.
"""

import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock

from worlds.tracker.map_controller import UTMapController, cmd_load_map, cmd_list_maps, cmd_reload_pack


class _Processor:
    """Fresh per-test commands dict; real command processor subclasses get
    their own dict via CommandMeta, this mirrors that isolation."""
    commands: dict = {}


def _ctx(**kwargs) -> SimpleNamespace:
    defaults = dict(slot=1, team=0, game="TestGame", ui=None,
                     set_notify=lambda *keys: None,
                     command_processor=type("Processor", (_Processor,), {"commands": {}}))
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _core(player_id=1, current_world=None):
    return SimpleNamespace(player_id=player_id, get_current_world=lambda: current_world, manual_items=[])


def _activation_world(**kwargs) -> SimpleNamespace:
    defaults = dict(map_page_maps=["map.json"], map_page_locations=["locations.json"],
                    item_page_items=[], item_page_item_layouts=[])
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestBuildTrackerWorld(unittest.TestCase):
    def test_no_tracker_world_attr_anywhere(self):
        ctx = _ctx()
        controller = UTMapController(ctx, _core(current_world=SimpleNamespace()))

        class ConnectedCls:
            pass

        controller.build_tracker_world(ConnectedCls)
        self.assertIsNone(ctx.tracker_world)

    def test_tracker_world_from_connected_class(self):
        ctx = _ctx()
        controller = UTMapController(ctx, _core(current_world=SimpleNamespace()))

        class ConnectedCls:
            tracker_world = {"map_page_folder": "maps", "location_setting_key": "icon"}

        controller.build_tracker_world(ConnectedCls)
        self.assertIsNotNone(ctx.tracker_world)
        self.assertEqual(ctx.tracker_world.map_page_folder, "maps")

    def test_tracker_world_from_current_world_instance(self):
        current_world = SimpleNamespace(tracker_world={"map_page_folder": "maps"})
        ctx = _ctx()
        controller = UTMapController(ctx, _core(current_world=current_world))

        class ConnectedCls:
            pass

        controller.build_tracker_world(ConnectedCls)
        self.assertIsNotNone(ctx.tracker_world)


class TestInit(unittest.TestCase):
    def test_auto_tab_defaults_on_for_plain_contexts(self):
        ctx = _ctx()
        UTMapController(ctx, _core())
        self.assertTrue(ctx.auto_tab)

    def test_auto_tab_left_alone_when_context_defines_it(self):
        ctx = _ctx(auto_tab=False)
        UTMapController(ctx, _core())
        self.assertFalse(ctx.auto_tab)


class TestSetMapVisible(unittest.TestCase):
    def _live(self, ctx):
        tabs = []
        app = SimpleNamespace(add_client_tab=lambda name, content: tabs.append((name, content)) or "handle",
                              remove_client_tab=lambda handle: tabs.append(("removed", handle)))
        stub = SimpleNamespace(MDApp=SimpleNamespace(get_running_app=lambda: app))
        return tabs, mock.patch.dict(sys.modules, {"kivymd": SimpleNamespace(app=stub), "kivymd.app": stub})

    def test_show_reuses_prebuilt_widget(self):
        ctx = _ctx()
        controller = UTMapController(ctx, _core())
        prebuilt = object()
        ctx._map_content = ctx.map_page = prebuilt
        tabs, patcher = self._live(ctx)
        with patcher, mock.patch("worlds.tracker.gui.build_map_view", side_effect=AssertionError("rebuilt")):
            controller.set_map_visible(True)
        self.assertEqual(tabs, [("map", prebuilt)])
        self.assertIs(ctx.map_page, prebuilt)
        self.assertTrue(ctx._show_map)

    def test_hide_drops_widget_so_next_show_rebuilds(self):
        ctx = _ctx()
        controller = UTMapController(ctx, _core())
        ctx._map_content = ctx.map_page = object()
        ctx.map_page_coords_func = lambda *args: None
        tabs, patcher = self._live(ctx)
        with patcher:
            controller.set_map_visible(True)
            controller.set_map_visible(False)
        self.assertEqual(tabs[-1], ("removed", "handle"))
        self.assertIsNone(ctx.map_page)
        self.assertIsNone(ctx._map_content)
        self.assertEqual(ctx.map_page_coords_func(), ({}, {}, {}))


class TestActivate(unittest.TestCase):
    def _stub_controller(self, ctx, core):
        controller = UTMapController(ctx, core)
        controller.prebuild_widget = lambda: None
        controller.load_pack = lambda: None
        controller.set_map_visible = lambda visible: None
        return controller

    def test_noop_without_app(self):
        ctx = _ctx()
        controller = self._stub_controller(ctx, _core())
        controller.activate(None)
        self.assertFalse(ctx._map_activated)

    def test_noop_without_tracker_world(self):
        ctx = _ctx()
        controller = self._stub_controller(ctx, _core())
        controller.activate(object())
        self.assertFalse(ctx._map_activated)

    def test_registers_commands_and_notify_keys(self):
        notified = []
        ctx = _ctx(set_notify=lambda *keys: notified.extend(keys))
        controller = self._stub_controller(ctx, _core())
        ctx.tracker_world = _activation_world(
            map_page_index=lambda _: 0,
            map_page_setting_key=None,
            location_setting_key="icon_key",
        )

        controller.activate(object())

        self.assertIn("1_0_UT_MAP", notified)
        self.assertIn("icon_key", notified)
        self.assertIs(ctx.command_processor.commands["load_map"], cmd_load_map)
        self.assertIs(ctx.command_processor.commands["list_maps"], cmd_list_maps)
        self.assertIs(ctx.command_processor.commands["reload_pack"], cmd_reload_pack)
        self.assertTrue(ctx._map_activated)

    def test_idempotent(self):
        calls = {"load_pack": 0}
        ctx = _ctx()
        controller = self._stub_controller(ctx, _core())
        controller.load_pack = lambda: calls.__setitem__("load_pack", calls["load_pack"] + 1)
        ctx.tracker_world = _activation_world(
            map_page_index=lambda _: 0, map_page_setting_key=None, location_setting_key=None)

        controller.activate(object())
        controller.activate(object())

        self.assertEqual(calls["load_pack"], 1)

    def test_load_pack_failure_skips_tab_and_leaves_only_reload_pack(self):
        """load_pack invalidates tracker_world on a bad external pack; /reload_pack is the retry."""
        ctx = _ctx()
        controller = self._stub_controller(ctx, _core())
        ctx.tracker_world = _activation_world(
            map_page_index=lambda _: 0, map_page_setting_key=None, location_setting_key=None)
        shown = []
        controller.set_map_visible = lambda visible: shown.append(visible)

        def failing_load_pack():
            ctx.tracker_world = None
        controller.load_pack = failing_load_pack

        controller.activate(object())

        self.assertEqual(shown, [])
        self.assertIn("reload_pack", ctx.command_processor.commands)
        self.assertNotIn("load_map", ctx.command_processor.commands)

    def _shown_tabs(self, **world):
        ctx = _ctx()
        controller = self._stub_controller(ctx, _core())
        shown = []
        controller.set_map_visible = lambda visible: shown.append(("map", visible))
        controller.set_items_visible = lambda visible: shown.append(("items", visible))
        ctx.tracker_world = _activation_world(
            map_page_index=lambda _: 0, map_page_setting_key=None, location_setting_key=None, **world)
        controller.activate(object())
        return shown

    def test_map_tab_needs_maps_and_locations(self):
        self.assertEqual(self._shown_tabs(), [("map", True)])
        self.assertEqual(self._shown_tabs(map_page_locations=[]), [])

    def test_item_tab_needs_items_and_layouts(self):
        layouts = [object()]
        self.assertEqual(self._shown_tabs(map_page_maps=[], item_page_items=["items.json"],
                                          item_page_item_layouts=layouts), [("items", True)])
        self.assertEqual(self._shown_tabs(map_page_maps=[], item_page_items=["items.json"]), [])


class TestHandleStoredData(unittest.TestCase):
    def _ready_ctx(self):
        ctx = _ctx(ui=object())
        controller = UTMapController(ctx, _core())
        ctx.tracker_world = SimpleNamespace(
            map_page_setting_key="mapkey", location_setting_key="iconkey")
        return ctx, controller

    def test_map_key_reloads_and_refreshes(self):
        ctx, controller = self._ready_ctx()
        calls = []
        controller.load_map = lambda mid: calls.append(("load_map", mid))
        ctx.updateTracker = lambda: calls.append(("refresh",))

        controller.handle_stored_data({"key": "mapkey"})

        self.assertEqual(calls, [("load_map", None), ("refresh",)])

    def test_icon_key_updates_icons_only(self):
        ctx, controller = self._ready_ctx()
        calls = []
        controller.load_map = lambda mid: calls.append("load_map")
        controller.update_location_icon_coords = lambda: calls.append("icons")

        controller.handle_stored_data({"key": "iconkey"})

        self.assertEqual(calls, ["icons"])

    def test_bulk_keys_icon_only(self):
        ctx, controller = self._ready_ctx()
        calls = []
        controller.update_location_icon_coords = lambda: calls.append("icons")

        controller.handle_stored_data({"keys": {"iconkey": "v", "other": "v"}})

        self.assertEqual(calls, ["icons"])

    def test_noop_without_ui(self):
        ctx, controller = self._ready_ctx()
        ctx.ui = None
        calls = []
        controller.load_map = lambda mid: calls.append("load_map")

        controller.handle_stored_data({"key": "mapkey"})

        self.assertEqual(calls, [])

    def test_noop_without_tracker_world(self):
        ctx, controller = self._ready_ctx()
        ctx.tracker_world = None
        calls = []
        controller.load_map = lambda mid: calls.append("load_map")

        controller.handle_stored_data({"key": "mapkey"})

        self.assertEqual(calls, [])


class TestDisconnect(unittest.TestCase):
    def test_resets_map_state_and_commands(self):
        ctx = _ctx(ui=object())
        controller = UTMapController(ctx, _core())
        controller.set_map_visible = lambda visible: None
        ctx.tracker_world = SimpleNamespace()
        ctx.command_processor.commands["load_map"] = cmd_load_map
        ctx.command_processor.commands["list_maps"] = cmd_list_maps
        ctx.command_processor.commands["reload_pack"] = cmd_reload_pack
        ctx.coord_dict = {1: []}
        ctx._map_activated = True
        ctx.logical_path_entrances.append("Door")

        controller.disconnect()

        self.assertIsNone(ctx.tracker_world)
        self.assertNotIn("load_map", ctx.command_processor.commands)
        self.assertNotIn("list_maps", ctx.command_processor.commands)
        self.assertNotIn("reload_pack", ctx.command_processor.commands)
        self.assertFalse(ctx._map_activated)
        self.assertEqual(ctx.logical_path_entrances, [])
        self.assertEqual(ctx.coord_dict, {})

    def test_safe_without_prior_activation(self):
        ctx = _ctx()
        controller = UTMapController(ctx, _core())
        controller.disconnect()  # should not raise
        self.assertIsNone(ctx.tracker_world)

    def test_failed_pack_still_drops_reload_pack(self):
        ctx = _ctx()
        controller = UTMapController(ctx, _core())
        ctx.command_processor.commands["reload_pack"] = cmd_reload_pack
        controller.disconnect()
        self.assertNotIn("reload_pack", ctx.command_processor.commands)


class TestReloadPack(unittest.TestCase):
    def _setup(self, **kwargs):
        calls = []
        ctx = _ctx(updateTracker=lambda: calls.append("refresh"), **kwargs)
        controller = UTMapController(ctx, _core())
        controller.load_pack = lambda: calls.append("load_pack")
        ctx.enable_maps = lambda: calls.append("enable_maps")
        ctx.load_map = lambda map_id: calls.append(("load_map", map_id))
        return ctx, calls

    def _reload(self, ctx, world_cls):
        with mock.patch.dict("worlds.AutoWorld.AutoWorldRegister.world_types", {"TestGame": world_cls}):
            cmd_reload_pack(SimpleNamespace(ctx=ctx))

    def test_rebuilds_the_world_and_returns_to_the_same_map(self):
        class Connected:
            tracker_world = {"map_page_folder": "maps"}

        ctx, calls = self._setup()
        ctx.map_id = 3
        ctx.root_pack_path = "ap:zip:old.zip"
        ctx.coord_dict = {1: []}
        self._reload(ctx, Connected)

        self.assertEqual(calls, ["load_pack", "enable_maps", ("load_map", 3), "refresh"])
        self.assertEqual(ctx.tracker_world.map_page_folder, "maps")
        self.assertIsNone(ctx.root_pack_path)
        self.assertEqual(ctx.coord_dict, {})

    def test_world_without_a_map_only_clears_state(self):
        class Connected:
            pass

        ctx, calls = self._setup()
        ctx.tracker_world = object()
        self._reload(ctx, Connected)

        self.assertIsNone(ctx.tracker_world)
        self.assertEqual(calls, [])

    def test_no_game_loaded(self):
        ctx, calls = self._setup(game="")
        with self.assertLogs("Client", level="INFO"):
            cmd_reload_pack(SimpleNamespace(ctx=ctx))
        self.assertEqual(calls, [])

    def test_failed_pack_can_be_retried(self):
        """enable_maps is a no-op once load_pack drops tracker_world, and the next reload rebuilds it."""
        class Connected:
            tracker_world = {"map_page_folder": "maps", "map_page_maps": ["map.json"],
                             "map_page_locations": ["locations.json"]}

        ctx = _ctx(updateTracker=lambda: None)
        controller = UTMapController(ctx, _core())
        controller.load_map = lambda map_id: None
        ctx.load_map = controller.load_map

        def failing_load_pack():
            ctx.tracker_world = None

        controller.load_pack = failing_load_pack
        self._reload(ctx, Connected)
        self.assertIsNone(ctx.tracker_world)
        self.assertNotIn("load_map", ctx.command_processor.commands)

        controller.load_pack = lambda: None
        controller.set_map_visible = lambda visible: None
        self._reload(ctx, Connected)
        self.assertIsNotNone(ctx.tracker_world)
        self.assertIn("load_map", ctx.command_processor.commands)


class TestLoadPack(unittest.TestCase):
    def test_populates_maps_locs_layouts_from_apworld_package(self):
        current_world = SimpleNamespace(settings=None)
        ctx = _ctx(ui=None)  # ui=None -> load_map's tail call bails immediately
        controller = UTMapController(ctx, _core(current_world=current_world))
        ctx.tracker_world = SimpleNamespace(
            external_pack_key="",
            map_page_folder="maps",
            map_page_maps=["map.json"],
            map_page_locations=["locations.json"],
            map_page_layouts=["layout.json"],
            map_page_groups=[("Region", ["map1"])],
            item_page_items=[],
            item_page_item_layouts=[],
        )

        fake_data = {
            "/maps/map.json": [{"name": "map1", "img": "map1.png"}],
            "/maps/locations.json": [],
            "/maps/layout.json": {},
        }
        with mock.patch("worlds.tracker.map_controller.load_json",
                         side_effect=lambda pack, path: fake_data[path]):
            controller.load_pack()

        self.assertEqual(ctx.maps, [{"name": "map1", "img": "map1.png"}])
        self.assertEqual(ctx.locs, [])
        self.assertEqual(ctx.layouts, [{}])
        self.assertEqual(ctx.map_groups, [("Region", ["map1"])])

    def test_items_pages_reach_load_items_keyed_by_name(self):
        ctx = _ctx(ui=None)
        controller = UTMapController(ctx, _core(current_world=SimpleNamespace(settings=None)))
        ctx.tracker_world = SimpleNamespace(
            external_pack_key="", map_page_folder="maps", map_page_maps=[], map_page_locations=[],
            map_page_layouts=[], map_page_groups=None, item_page_items=["items.json", ""],
            item_page_item_layouts=[])
        loaded = []
        controller.load_items = loaded.append
        fake_data = {"/maps/items.json": [{"name": "Sword", "type": "toggle"}, {"name": "Bomb", "type": "consumable"}]}
        with mock.patch("worlds.tracker.map_controller.load_json",
                        side_effect=lambda pack, path: fake_data[path]):
            controller.load_pack()

        self.assertEqual(loaded, [{"Sword": {"name": "Sword", "type": "toggle"},
                                   "Bomb": {"name": "Bomb", "type": "consumable"}}])


class TestNestedPack(unittest.TestCase):
    class _Settings(dict):
        _changed = False

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.pack = os.path.join(folder, "my-pack-1.0.zip")

    def _load(self, entry, nested):
        with zipfile.ZipFile(self.pack, "w") as pack:
            pack.writestr(entry, '[{"name": "map1"}]')
        world = SimpleNamespace(settings=self._Settings(pack=self.pack))
        ctx = _ctx()
        controller = UTMapController(ctx, _core(current_world=world))
        ctx.tracker_world = SimpleNamespace(
            external_pack_key="pack", nested_pack=nested, map_page_folder="", map_page_maps=["maps/maps.json"],
            map_page_locations=[], map_page_layouts=[], map_page_groups=[], item_page_items=[],
            item_page_item_layouts=[])
        controller.load_pack()
        self.assertTrue(controller.set_root_pack_path())
        return ctx

    def test_nested_pack_reads_under_the_folder_named_after_the_zip(self):
        ctx = self._load("my-pack-1.0/maps/maps.json", nested=True)
        self.assertEqual(ctx.maps, [{"name": "map1"}])
        self.assertEqual(ctx.root_pack_path, f"ap:zip:{self.pack}/my-pack-1.0")

    def test_flat_pack_reads_from_the_zip_root(self):
        ctx = self._load("maps/maps.json", nested=False)
        self.assertEqual(ctx.maps, [{"name": "map1"}])
        self.assertEqual(ctx.root_pack_path, f"ap:zip:{self.pack}")

    def test_missing_page_names_the_nested_path(self):
        with self.assertLogs("Client", level="WARNING") as logs:
            ctx = self._load("maps/maps.json", nested=True)
        self.assertEqual(ctx.maps, [])
        self.assertIn("my-pack-1.0/maps/maps.json", logs.output[0])


class TestItemLayouts(unittest.TestCase):
    def test_dict_and_list_layouts_become_sections(self):
        from worlds.tracker import ItemLayoutSection, UTMapTabData
        data = UTMapTabData(1, 0, item_page_item_layouts={"name": "All", "items": "Everything", "cols": 10},
                            map_page_item_layouts_left=[{"name": "A", "items": ["x"]},
                                                        {"name": "B", "items": "y", "orientation": "tb", "rows": 2}])
        self.assertIsInstance(data.item_page_item_layouts[0], ItemLayoutSection)
        self.assertEqual(data.item_page_item_layouts[0].items, ["Everything"])
        self.assertEqual(data.item_page_item_layouts[0].cols, 10)
        self.assertEqual([section.name for section in data.map_page_item_layouts_left], ["A", "B"])
        self.assertEqual(data.map_page_item_layouts_left[1].orientation, "tb")
        self.assertEqual(data.map_page_item_layouts_right, [])
        self.assertFalse(data.nested_pack)


class TestLoadMap(unittest.TestCase):
    def _setup(self, current_world, hide_excluded=False, use_split=True):
        captured = []
        ctx = _ctx(ui=SimpleNamespace(), server_locations={1, 2, 3})
        core = _core(current_world=current_world)
        core.hide_excluded = hide_excluded
        core.use_split = use_split
        core.multiworld = SimpleNamespace(regions=SimpleNamespace(entrance_cache={1: {}}))
        controller = UTMapController(ctx, core)
        ctx.map_page_coords_func = lambda coords, *_: captured.append(coords) or ({}, {}, {})
        ctx.tracker_world = SimpleNamespace(
            external_pack_key="", map_page_folder="maps", poptracker_name_mapping=None,
            poptracker_entrance_mapping=None, location_setting_key=None)
        ctx.maps = [{"name": "map1", "img": "map1.png"}]
        ctx.locs = [
            {"name": "Area", "sections": [{"name": "Loc A"}, {"name": "Loc B"}],
             "map_locations": [{"map": "map1", "x": 10, "y": 20}]},
            {"name": "Area 2", "sections": [{"name": "Loc C"}],
             "map_locations": [{"map": "map1", "x": 30, "y": 40}]},
        ]
        return ctx, controller, captured

    def _world(self, hidden):
        from BaseClasses import LocationProgressType
        locations = [
            SimpleNamespace(name="Loc A", address=1, progress_type=LocationProgressType.DEFAULT, parent_region=None),
            SimpleNamespace(name="Loc B", address=2, progress_type=LocationProgressType.EXCLUDED, parent_region=None),
            SimpleNamespace(name="Loc C", address=3, progress_type=LocationProgressType.EXCLUDED, parent_region=None),
        ]
        return SimpleNamespace(ut_map_page_hidden_locations=hidden, get_locations=lambda: locations)

    def _load(self, controller):
        world_types = {"TestGame": SimpleNamespace(location_name_to_id={"Loc A": 1, "Loc B": 2, "Loc C": 3})}
        with mock.patch.dict("worlds.AutoWorld.AutoWorldRegister.world_types", world_types):
            controller.load_map(0)

    def test_item_page_without_maps_still_sets_pack_root(self):
        class PackWorld:
            pass
        PackWorld.__module__ = "worlds.testgame"
        ctx, controller, _ = self._setup(PackWorld())
        ctx.maps = []
        ctx.stored_data = {}
        ctx.auto_tab = True
        ctx.map_id = None
        ctx.tracker_world.map_page_setting_key = None
        ctx.tracker_world.map_page_index = lambda _: 0
        ctx.tracker_world.item_page_items = ["items.json"]
        ctx.tracker_world.item_page_item_layouts = [object()]

        controller.load_map(None)

        self.assertEqual(ctx.root_pack_path, "ap:worlds.testgame/maps")
        self.assertIsNone(ctx.map_id)

    def test_missing_world_skips_map(self):
        ctx, controller, captured = self._setup(current_world=None)
        with self.assertLogs("Client", level="ERROR"):
            self._load(controller)
        self.assertIsNone(ctx.map_id)
        self.assertEqual(captured, [])

    def test_excluded_locations_shown_by_default(self):
        _, controller, captured = self._setup(self._world({}))
        self._load(controller)
        self.assertEqual(captured, [{(10, 20): ([1, 2], None), (30, 40): ([3], None)}])

    def test_hide_excluded_drops_excluded_sections_and_markers(self):
        hidden = {"map1": []}
        _, controller, captured = self._setup(self._world(hidden), hide_excluded=True)
        self._load(controller)
        self.assertEqual(captured, [{(10, 20): ([1], None)}])
        self.assertEqual(hidden, {"map1": []})

    def test_split_setting_comes_from_tracker_core(self):
        seen = []
        ctx, controller, _ = self._setup(self._world({}), use_split=False)
        ctx.map_page_coords_func = lambda coords, d, dl, use_split, size: seen.append(use_split) or ({}, {}, {})
        self._load(controller)
        self.assertEqual(seen, [False])


class TestItemPanels(unittest.TestCase):
    def _controller(self):
        events = []
        ctx = _ctx(persist_seed_data=lambda: events.append("persist"),
                   updateTracker=lambda: events.append("refresh"))
        core = _core()
        return ctx, core, UTMapController(ctx, core), events

    def test_update_items_feeds_both_panels(self):
        ctx, core, controller, _ = self._controller()
        fed = []
        ctx.map_page = SimpleNamespace(update_items=lambda inventory, manual: fed.append(("map", dict(inventory), manual)))
        ctx.item_page = SimpleNamespace(update_items=lambda inventory, manual: fed.append(("items", dict(inventory), manual)))
        core.manual_items.append("Bomb")

        controller.update_items(SimpleNamespace(all_items={"Sword": 1}))

        self.assertEqual(fed, [("map", {"Sword": 1}, ["Bomb"]), ("items", {"Sword": 1}, ["Bomb"])])

    def test_update_items_without_panels_is_a_noop(self):
        _, _, controller, _ = self._controller()
        controller.update_items(SimpleNamespace(all_items={"Sword": 1}))

    def test_manual_collect_uncollect_reset(self):
        ctx, core, _, events = self._controller()
        ctx.manually_collect_item("Bomb")
        ctx.manually_collect_item("Bomb")
        ctx.manually_collect_item("Sword")
        self.assertEqual(core.manual_items, ["Bomb", "Bomb", "Sword"])
        ctx.manually_uncollect_item("Bomb")
        self.assertEqual(core.manual_items, ["Bomb", "Sword"])
        ctx.manually_collect_item("Bomb")
        ctx.manually_reset_item("Bomb")
        self.assertEqual(core.manual_items, ["Sword"])
        self.assertEqual(events, ["persist", "refresh"] * 6)

    def test_uncollect_and_reset_of_uncollected_item_do_nothing(self):
        ctx, core, _, events = self._controller()
        ctx.manually_uncollect_item("Bomb")
        ctx.manually_reset_item("Bomb")
        self.assertEqual(core.manual_items, [])
        self.assertEqual(events, [])

    def test_manual_collect_on_overlay_refreshes_without_persisting(self):
        refreshed = []
        ctx = _ctx(tracker_overlay_refresh=lambda: refreshed.append(True))
        core = _core()
        UTMapController(ctx, core)
        ctx.manually_collect_item("Bomb")
        self.assertEqual(core.manual_items, ["Bomb"])
        self.assertEqual(refreshed, [True])

    def test_clear_path_drops_entrances_and_refreshes(self):
        ctx, _, _, events = self._controller()
        ctx.logical_path_entrances.extend(["Door", "Gate"])
        ctx.clear_path()
        self.assertEqual(ctx.logical_path_entrances, [])
        self.assertEqual(events, ["refresh"])


class TestNarratedActivate(unittest.IsolatedAsyncioTestCase):
    """With a frontend that draws loading statuses the pack loads after "Loading map pack..."
    is on screen, the tracker refreshes onto the map, and the overlay drops."""

    def _setup(self, events, load_pack):
        async def show_loading_status(message):
            events.append(("status", message))

        app = SimpleNamespace(show_loading_status=show_loading_status, hide_loading=lambda: events.append(("hide",)))
        ctx = _ctx(ui=app, updateTracker=lambda: events.append(("refresh",)))
        controller = UTMapController(ctx, _core())
        controller.prebuild_widget = lambda: None
        controller.load_pack = load_pack
        controller.set_map_visible = lambda visible: None
        ctx.tracker_world = _activation_world(
            map_page_index=lambda _: 0, map_page_setting_key=None, location_setting_key=None)
        return app, ctx, controller

    async def test_activation_waits_for_the_status_then_refreshes_and_hides(self):
        events = []
        app, ctx, controller = self._setup(events, lambda: events.append(("load_pack",)))

        controller.activate(app)
        self.assertTrue(ctx._map_activation_pending)
        self.assertFalse(ctx._map_activated)
        controller.activate(app)
        await ctx._map_activation_task

        self.assertEqual(events, [("status", "Loading map pack..."), ("load_pack",), ("refresh",), ("hide",)])
        self.assertTrue(ctx._map_activated)
        self.assertFalse(ctx._map_activation_pending)

    async def test_failed_pack_load_still_drops_the_overlay(self):
        events = []

        def failing_load_pack():
            raise RuntimeError("bad pack")

        app, ctx, controller = self._setup(events, failing_load_pack)
        controller.activate(app)
        with self.assertLogs("Client", level="ERROR"):
            await ctx._map_activation_task
        self.assertEqual(events[-1], ("hide",))
        self.assertFalse(ctx._map_activation_pending)
        self.assertFalse(ctx._map_activated)


class TestJsoncPackLoading(unittest.TestCase):
    JSONC = b'\xef\xbb\xbf{\r\n  // comment\r\n  "url": "http://x.y/z", /* block */\r\n  "list": [1, 2,],\r\n}\r\n'
    EXPECTED = {"url": "http://x.y/z", "list": [1, 2]}

    def test_load_json_zip_tolerates_comments_and_trailing_commas(self):
        from worlds.tracker.map_controller import load_json_zip
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pack.zip")
            with zipfile.ZipFile(path, "w") as pack:
                pack.writestr("maps/maps.json", self.JSONC)
            self.assertEqual(load_json_zip(path, "maps/maps.json"), self.EXPECTED)

    def test_load_json_reads_package_resource(self):
        from worlds.tracker.map_controller import load_json
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "jsoncpack", "maps"))
            open(os.path.join(folder, "jsoncpack", "__init__.py"), "w").close()
            with open(os.path.join(folder, "jsoncpack", "maps", "maps.json"), "wb") as f:
                f.write(self.JSONC)
            sys.path.insert(0, folder)
            try:
                self.assertEqual(load_json("jsoncpack", "/maps/maps.json"), self.EXPECTED)
            finally:
                sys.path.remove(folder)
                sys.modules.pop("jsoncpack", None)

    def test_strict_json_keeps_strings_with_escaped_quotes(self):
        from worlds.tracker.map_controller import _parse_pack_json
        self.assertEqual(_parse_pack_json(rb'{"a": ["x\",]", 1]}', "strict.json"), {"a": ['x",]', 1]})


if __name__ == "__main__":
    unittest.main()
