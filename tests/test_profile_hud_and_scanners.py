#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for Slice D: OCR scanners, live_coach, HUD, and win_launcher profile isolation."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import equip_visual_scanner as evs
import equipment_advisor as ea
import hud_badges as hb
from hud_controller_base import HUDControllerBase
import linux_diegetic_hud as ldh
import live_coach as lc
import note_advisor as na
import note_visual_scanner as nvs
import profile_store
import roster_detail_parser as rdp
import roster_pool as rp
import roster_visual_scanner as rvs
import storage_io
import win_launcher


class _DummyHUDController(HUDControllerBase):
    def __init__(self) -> None:
        self._init_controller_base()
        self.profile_changed_calls: list[tuple[str, str]] = []

    def _on_profile_changed(self, old_profile_id: str, new_profile_id: str, info=None) -> None:
        self.profile_changed_calls.append((old_profile_id, new_profile_id))

    def _update_header(self, header_markup: str) -> None:
        pass

    def set_markup(self, markup_str: str, **kwargs) -> None:
        pass

    def hide_all_badges(self) -> None:
        pass

    def _apply_current_markup(self, sync_badges=None) -> None:
        pass

    def sync_position_and_raise(self, force: bool = False, sync_badges=None):
        pass


class _DummyVar:
    def __init__(self, value: str = "") -> None:
        self._val = value

    def get(self) -> str:
        return self._val

    def set(self, value: str) -> None:
        self._val = str(value)


class TestProfileScannersAndHUD(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base_dir = self._tmp.name
        os.makedirs(os.path.join(self.base_dir, "data"), exist_ok=True)
        os.makedirs(os.path.join(self.base_dir, "config"), exist_ok=True)
        self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        os.environ.pop("LQSN_PROFILE", None)
        self._base_patch = mock.patch.object(storage_io, "get_base_dir", return_value=self.base_dir)
        self._base_patch.start()
        self._ps_base_patch = mock.patch.object(profile_store, "get_base_dir", return_value=self.base_dir)
        self._ps_base_patch.start()
        lc.reset_role_identity_tracker()

    def tearDown(self) -> None:
        lc.reset_role_identity_tracker()
        self._ps_base_patch.stop()
        self._base_patch.stop()
        self._env_patch.stop()
        self._tmp.cleanup()

    def _bind_two_profiles(self) -> None:
        profile_store.record_seen_profile("10001", "主号甲", source="log", base_dir=self.base_dir)
        profile_store.record_seen_profile("20002", "小号乙", source="log", base_dir=self.base_dir, auto_switch=False)
        profile_store.set_active_profile("default", base_dir=self.base_dir)

    def test_note_visual_scanner_routes_per_profile_and_respects_monkeypatch(self) -> None:
        self._bind_two_profiles()
        primary_note_path = profile_store.get_note_pool_path(profile_id="default", base_dir=self.base_dir)
        secondary_note_path = profile_store.get_note_pool_path(profile_id="20002", base_dir=self.base_dir)

        sess = nvs.NoteVisualScanSession()
        sess.buckets["own"].cards["k1"] = {
            "actor_id": 1002,
            "actor_name": "龙宫寺",
            "score": 680,
            "rank": 7,
            "stats": {},
        }
        res_p = sess.commit_to_pool()
        self.assertTrue(res_p["ok"])
        self.assertTrue(os.path.isfile(primary_note_path))
        self.assertFalse(os.path.isfile(secondary_note_path))

        # Switch to secondary and commit again via the SAME session class without pool_file arg.
        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        sess2 = nvs.NoteVisualScanSession()
        sess2.buckets["own"].cards["k2"] = {
            "actor_id": 1021,
            "actor_name": "千圣",
            "score": 710,
            "rank": 7,
            "stats": {},
        }
        res_s = sess2.commit_to_pool()
        self.assertTrue(res_s["ok"])
        self.assertTrue(os.path.isfile(secondary_note_path))

        p_data = na.load_note_pool(primary_note_path)
        s_data = na.load_note_pool(secondary_note_path)
        self.assertTrue(any(int(v.get("actor_id") or 0) == 1002 for v in (p_data.get("own_notes") or {}).values()))
        self.assertFalse(any(int(v.get("actor_id") or 0) == 1021 for v in (p_data.get("own_notes") or {}).values()))
        self.assertTrue(any(int(v.get("actor_id") or 0) == 1021 for v in (s_data.get("own_notes") or {}).values()))
        self.assertFalse(any(int(v.get("actor_id") or 0) == 1002 for v in (s_data.get("own_notes") or {}).values()))

        # Respect monkeypatched note_advisor.NOTE_POOL_CACHE_FILE.
        patched_path = os.path.join(self.base_dir, "custom_patched_note_pool.json")
        with mock.patch.object(na, "NOTE_POOL_CACHE_FILE", patched_path):
            self.assertEqual(nvs._resolve_note_pool_path(), patched_path)

    def test_equip_visual_scanner_routes_per_profile_and_respects_monkeypatch(self) -> None:
        self._bind_two_profiles()
        primary_eq_path = profile_store.get_equip_pool_path(profile_id="default", base_dir=self.base_dir)
        secondary_eq_path = profile_store.get_equip_pool_path(profile_id="20002", base_dir=self.base_dir)

        s1 = evs.EquipVisualScanSession()
        s1.ssr_cards[11001] = {"cfg_id": 11001, "level": 30, "awake_level": 0, "break_level": 0}
        m1 = s1.commit_to_pool()
        self.assertTrue(m1["ok"])
        self.assertTrue(os.path.isfile(primary_eq_path))
        self.assertFalse(os.path.isfile(secondary_eq_path))

        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        s2 = evs.EquipVisualScanSession()
        s2.ssr_cards[11002] = {"cfg_id": 11002, "level": 40, "awake_level": 1, "break_level": 2}
        m2 = s2.commit_to_pool()
        self.assertTrue(m2["ok"])
        self.assertTrue(os.path.isfile(secondary_eq_path))

        with open(primary_eq_path, encoding="utf-8") as f:
            p_eq = json.load(f)
        with open(secondary_eq_path, encoding="utf-8") as f:
            s_eq = json.load(f)
        self.assertIn("11001", p_eq.get("owned_cards") or {})
        self.assertNotIn("11002", p_eq.get("owned_cards") or {})
        self.assertIn("11002", s_eq.get("owned_cards") or {})
        self.assertNotIn("11001", s_eq.get("owned_cards") or {})

        # SupportSelectScanSession also isolates.
        sup = evs.SupportSelectScanSession()
        sup.lender_items[("11002", "大佬A")] = {
            "cfg_id": 11002,
            "lender_name": "大佬A",
            "level": 50,
            "awake_level": 3,
        }
        r_sup = sup.commit_to_pool()
        self.assertTrue(r_sup.get("ok"))
        with open(primary_eq_path, encoding="utf-8") as f:
            p_eq_after = json.load(f)
        with open(secondary_eq_path, encoding="utf-8") as f:
            s_eq_after = json.load(f)
        self.assertFalse(p_eq_after.get("borrow_lenders"))
        self.assertTrue(s_eq_after.get("borrow_lenders"))

        patched_path = os.path.join(self.base_dir, "custom_patched_equip_pool.json")
        with mock.patch.object(ea, "EQUIP_POOL_FILE", patched_path):
            self.assertEqual(evs._resolve_equip_pool_path(), patched_path)

    def test_roster_scanner_and_detail_parser_dynamic_pool_path(self) -> None:
        self._bind_two_profiles()
        primary_roster = profile_store.get_roster_pool_path(profile_id="default", base_dir=self.base_dir)
        secondary_roster = profile_store.get_roster_pool_path(profile_id="20002", base_dir=self.base_dir)

        sess = rvs.RosterVisualScanSession(use_layer2_hints=False)
        ctrl = rdp.RosterDetailAutoCaptureController()
        try:
            self.assertEqual(os.path.abspath(sess.pool_path), os.path.abspath(primary_roster))
            self.assertEqual(os.path.abspath(ctrl.pool_path), os.path.abspath(primary_roster))

            sess.cards_by_key["1002_10000_PF"] = {
                "card_key": "1002_10000_PF",
                "actor_id": 1002,
                "actor_name": "龙宫寺",
                "score": 10000,
                "tier": "SS+",
                "positions": ["PF"],
                "style": "全能",
            }
            sess.finalize_and_save(force_authoritative=False)
            self.assertTrue(os.path.isfile(primary_roster))
            self.assertFalse(os.path.isfile(secondary_roster))

            # Dynamic switch WITHOUT recreating sess or ctrl.
            profile_store.set_active_profile("20002", base_dir=self.base_dir)
            self.assertEqual(os.path.abspath(sess.pool_path), os.path.abspath(secondary_roster))
            self.assertEqual(os.path.abspath(ctrl.pool_path), os.path.abspath(secondary_roster))

            ctrl._commit_card_to_pool({
                "card_key": "1021_11000_PG",
                "actor_id": 1021,
                "actor_name": "千圣",
                "score": 11000,
                "tier": "SSS",
                "positions": ["PG"],
                "style": "技巧",
            })
            p_pool = rp.load_roster_pool(primary_roster)
            s_pool = rp.load_roster_pool(secondary_roster)
            p_ids = {int(c.get("actor_id") or 0) for c in (p_pool.get("active_roster") or [])}
            s_ids = {int(c.get("actor_id") or 0) for c in (s_pool.get("active_roster") or [])}
            self.assertEqual(p_ids, {1002})
            self.assertEqual(s_ids, {1021})

            patched_path = os.path.join(self.base_dir, "custom_patched_roster_pool.json")
            with mock.patch.object(rp, "ROSTER_POOL_PATH", patched_path):
                self.assertEqual(os.path.abspath(sess.pool_path), os.path.abspath(patched_path))
                self.assertEqual(os.path.abspath(ctrl.pool_path), os.path.abspath(patched_path))
        finally:
            ctrl.close()

    def test_live_coach_role_detection_auto_switch_and_friend_ignore(self) -> None:
        state: dict = {}
        eq_cache = {"path": "/old/equip_pool.json", "mtime": 123.0, "whistle_awake": 5}
        pref_cache = {"sentinel": 1}
        with (
            mock.patch.object(lc, "EQUIP_POOL_CACHE", eq_cache),
            mock.patch.object(lc, "EQUIP_PREF_STAT_CACHE", pref_cache),
        ):
            # First login binds primary profile (real game log format: client.cs_choose_role { uid = ... }).
            r1 = lc.process_role_identity_line(
                "request_call: client.cs_choose_role { uid = 10001 }",
                state=state,
                base_dir=self.base_dir,
            )
            self.assertIsNotNone(r1)
            self.assertTrue(r1["is_primary"])
            self.assertFalse(r1["switched"])

            # Same-roleId SDK CommitEvent updates roleName cleanly.
            r1_nm = lc.process_role_identity_line(
                '[SDK_JF] CommitEvent {"roleId":"10001","roleName":"星奈主号"}',
                state=state,
                base_dir=self.base_dir,
            )
            self.assertIsNotNone(r1_nm)
            self.assertEqual(r1_nm["role_name"], "星奈主号")
            self.assertEqual(profile_store.get_active_profile_info(base_dir=self.base_dir)["display_name"], "星奈主号")

            # Friend batch lookup & mismatched CommitEvent MUST NOT switch or rename profile.
            self.assertIsNone(
                lc.process_role_identity_line(
                    "request_call: friend.cs_batch_get_role_info { eid = 99999, uid = 99999 }",
                    state=state,
                    base_dir=self.base_dir,
                )
            )
            self.assertIsNone(
                lc.process_role_identity_line(
                    "dispatch: friend.cs_batch_get_role_info {",
                    state=state,
                    base_dir=self.base_dir,
                )
            )
            self.assertIsNone(
                lc.process_role_identity_line(
                    '  eid = 88888, name = "路人甲"',
                    state=state,
                    base_dir=self.base_dir,
                )
            )
            self.assertIsNone(
                lc.process_role_identity_line(
                    "}",
                    state=state,
                    base_dir=self.base_dir,
                )
            )
            self.assertIsNone(
                lc.process_role_identity_line(
                    '[SDK_JF] CommitEvent {"roleId":"99999","roleName":"别人家大佬"}',
                    state=state,
                    base_dir=self.base_dir,
                )
            )
            self.assertEqual(profile_store.get_active_profile_id(base_dir=self.base_dir), "default")
            self.assertEqual(profile_store.get_active_profile_info(base_dir=self.base_dir)["display_name"], "星奈主号")

            # Secondary account login triggers switch, cache clear, and notice (real sc_enter_game + same-roleId CommitEvent).
            r2 = lc.process_role_identity_line(
                "dispatch: client.sc_enter_game { eid = 20002, uid = 20002 }",
                state=state,
                base_dir=self.base_dir,
            )
            self.assertIsNotNone(r2)
            self.assertTrue(r2["switched"])
            self.assertEqual(r2["profile_id"], "20002")
            self.assertEqual(eq_cache, {"path": "", "mtime": 0.0, "whistle_awake": 1})
            self.assertEqual(pref_cache, {"sentinel": 1})
            self.assertEqual(state["active_profile_info"]["profile_id"], "20002")
            self.assertIn("已自动切换账号：", state["profile_notice"]["hud_text"])

            r2_nm = lc.process_role_identity_line(
                '[SDK_JF] CommitEvent {"roleId":"20002","roleName":"二号小可爱"}',
                state=state,
                base_dir=self.base_dir,
            )
            self.assertIsNotNone(r2_nm)
            self.assertEqual(r2_nm["role_name"], "二号小可爱")
            self.assertEqual(profile_store.get_active_profile_info(base_dir=self.base_dir)["display_name"], "二号小可爱")

            # Switch back to primary.
            r3 = lc.process_role_identity_line(
                "request_call: client.cs_choose_role { uid = 10001 }",
                state=state,
                base_dir=self.base_dir,
            )
            self.assertIsNotNone(r3)
            self.assertTrue(r3["switched"])
            self.assertEqual(r3["profile_id"], "default")
            self.assertIn("已自动切换账号：星奈主号", state["profile_notice"]["hud_text"])

    def test_hud_badges_and_controller_revision_reload(self) -> None:
        self._bind_two_profiles()
        info = profile_store.get_active_profile_info(base_dir=self.base_dir)
        payload = hb.build_profile_switch_notice_payload(info, revision=5)
        self.assertEqual(payload["kind"], "notice")
        self.assertIn("已自动切换账号：主号甲", payload["hud_text"])
        specs = hb.build_profile_switch_badge_specs(info, revision=5)
        self.assertEqual(len(specs), 1)
        self.assertTrue(specs[0]["remote_banner"])

        ctrl = _DummyHUDController()
        ctrl._last_note_adv = {"dummy": 1}
        ctrl._last_pregame_card = {"dummy": 2}
        ctrl._active_badge_specs = [{"left": "old"}]
        ctrl._live_scan_sig = ("old",)

        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        changed = ctrl._sync_profile_state_if_changed({})
        self.assertTrue(changed)
        self.assertIsNone(ctrl._last_note_adv)
        self.assertIsNone(ctrl._last_pregame_card)
        self.assertEqual(ctrl._active_badge_specs, [])
        self.assertIsNone(ctrl._live_scan_sig)
        self.assertEqual(ctrl.profile_changed_calls, [("default", "20002")])
        self.assertIsNotNone(ctrl._remote_banner_state)
        self.assertIn("已自动切换账号：小号乙", ctrl._remote_banner_state["hud_text"])

        # External profile_notice on state is consumed cleanly once.
        ext_notice = {
            "key": "profile:99:default",
            "kind": "notice",
            "tag": "账号切换",
            "hud_text": "已自动切换账号：主号甲",
            "level": "info",
        }
        ctrl._sync_profile_state_if_changed({"profile_notice": ext_notice})
        self.assertEqual(ctrl._remote_banner_state["key"], "profile:99:default")

    def test_win_launcher_and_linux_hud_profile_resolution_and_switcher(self) -> None:
        self._bind_two_profiles()
        p_note = profile_store.get_note_pool_path(profile_id="default", base_dir=self.base_dir, ensure_parent=True)
        s_note = profile_store.get_note_pool_path(profile_id="20002", base_dir=self.base_dir, ensure_parent=True)
        with open(p_note, "w", encoding="utf-8") as f:
            json.dump({"own_notes": {"p1": {"actor_id": 1002}}}, f)
        with open(s_note, "w", encoding="utf-8") as f:
            json.dump({"own_notes": {"s1": {"actor_id": 1021}}}, f)
        # Force identical mtimes to verify path-change invalidation!
        os.utime(p_note, (1700000000, 1700000000))
        os.utime(s_note, (1700000000, 1700000000))

        # Write distinct daily_status.json for primary vs secondary.
        p_daily = profile_store.get_daily_status_path(profile_id="default", base_dir=self.base_dir, ensure_parent=True)
        s_daily = profile_store.get_daily_status_path(profile_id="20002", base_dir=self.base_dir, ensure_parent=True)
        with mock.patch.object(win_launcher.daily_tracker, "get_daily_progress") as m_daily:
            m_daily.return_value = {"logs_found": False, "has_manual_override": False}
            with open(p_daily, "w", encoding="utf-8") as f:
                json.dump({}, f)
            win_launcher.load_daily_memo_structured(log_dir=None, base_dir=self.base_dir)
            self.assertEqual(os.path.abspath(m_daily.call_args.kwargs["cache_file"]), os.path.abspath(p_daily))

            profile_store.set_active_profile("20002", base_dir=self.base_dir)
            with open(s_daily, "w", encoding="utf-8") as f:
                json.dump({}, f)
            win_launcher.load_daily_memo_structured(log_dir=None, base_dir=self.base_dir)
            self.assertEqual(os.path.abspath(m_daily.call_args.kwargs["cache_file"]), os.path.abspath(s_daily))

        # Test linux_diegetic_hud dynamic path helper.
        self.assertEqual(
            os.path.abspath(ldh._resolve_active_note_pool_file(base_dir=self.base_dir)),
            os.path.abspath(s_note),
        )
        profile_store.set_active_profile("default", base_dir=self.base_dir)
        self.assertEqual(
            os.path.abspath(ldh._resolve_active_note_pool_file(base_dir=self.base_dir)),
            os.path.abspath(p_note),
        )

        # Test win_launcher minimal headless switcher & cache reload.
        fake_app = win_launcher.LQSNCoachDesktopApp.__new__(win_launcher.LQSNCoachDesktopApp)
        fake_app._note_pool_cache = {}
        fake_app._note_pool_mtime = -2.0
        fake_app._note_pool_path = ""
        fake_app._profile_revision = profile_store.get_profile_revision(base_dir=self.base_dir)
        fake_app._active_profile_id = "default"
        fake_app._profile_options = []
        fake_app.var_profile = _DummyVar("")
        fake_app.var_scan_status = _DummyVar("")
        fake_app.cb_profile = None
        fake_app._dashboard_engine = None
        fake_app.mirror = None
        fake_app._closing = False
        fake_app.hud = _DummyHUDController()
        fake_app._record_runtime_error = lambda *a, **k: None
        fake_app._refresh_dashboard_live_summary = lambda *a, **k: None

        with mock.patch.object(win_launcher.pc, "BASE_DIR", self.base_dir):
            fake_app._refresh_profile_switcher()
            self.assertIn("p1", fake_app._get_note_pool().get("own_notes", {}))
            fake_app._on_profile_selected("小号乙")
            self.assertEqual(profile_store.get_active_profile_id(base_dir=self.base_dir), "20002")
            self.assertIn("s1", fake_app._get_note_pool().get("own_notes", {}))
            self.assertIn("已切换账号：小号乙", fake_app.var_scan_status.get())

    def test_clear_profile_caches_invokes_public_invalidators_without_stripping_keys(self) -> None:
        calls: list[str] = []

        class _FakeMod:
            def __init__(self, name: str, eq_cache=None):
                self._name = name
                if eq_cache is not None:
                    self.EQUIP_POOL_CACHE = eq_cache

            def invalidate_profile_caches(self) -> None:
                calls.append(self._name)
                if hasattr(self, "EQUIP_POOL_CACHE"):
                    self.EQUIP_POOL_CACHE["path"] = ""
                    self.EQUIP_POOL_CACHE["mtime"] = 0.0
                    self.EQUIP_POOL_CACHE["whistle_awake"] = 1

        cc_eq = {"path": "/p/equip.json", "mtime": 9.0, "whistle_awake": 4}
        fake_mods = {
            "coach_catalogs": _FakeMod("coach_catalogs", eq_cache=cc_eq),
            "note_advisor": _FakeMod("note_advisor"),
            "equipment_advisor": _FakeMod("equipment_advisor"),
            "roster_pool": _FakeMod("roster_pool"),
            "skill_advisor": _FakeMod("skill_advisor"),
        }
        with (
            mock.patch.dict(sys.modules, fake_mods),
            mock.patch.object(lc, "EQUIP_POOL_CACHE", cc_eq),
        ):
            lc.clear_profile_caches()

        self.assertEqual(
            set(calls),
            {"coach_catalogs", "note_advisor", "equipment_advisor", "roster_pool", "skill_advisor"},
        )
        self.assertEqual(cc_eq, {"path": "", "mtime": 0.0, "whistle_awake": 1})

    def test_win_launcher_prefers_invalidate_profile_caches_and_consumes_mirror_notice(self) -> None:
        self._bind_two_profiles()
        fake_app = win_launcher.LQSNCoachDesktopApp.__new__(win_launcher.LQSNCoachDesktopApp)
        fake_app._note_pool_cache = {}
        fake_app._note_pool_mtime = -2.0
        fake_app._note_pool_path = ""
        fake_app._profile_revision = profile_store.get_profile_revision(base_dir=self.base_dir)
        fake_app._active_profile_id = "default"
        fake_app.var_scan_status = _DummyVar("")
        fake_app.mirror = None
        fake_app._closing = False
        fake_app._refresh_dashboard_live_summary = lambda *a, **k: None

        banners: list[dict] = []

        class _BannerHUD:
            def set_remote_update_banner(self, payload):
                banners.append(dict(payload))

        fake_app.hud = _BannerHUD()

        inv_calls: list[str] = []

        class _NewEng:
            def invalidate_profile_caches(self, rebuild_snapshot: bool = True) -> None:
                inv_calls.append(f"profile:{rebuild_snapshot}")

            def invalidate_caches(self) -> None:
                inv_calls.append("legacy")

            def notify_pool_updated(self, event=None) -> None:
                inv_calls.append("notify")

        class _OldEng:
            def invalidate_caches(self) -> None:
                inv_calls.append("legacy")

            def notify_pool_updated(self, event=None) -> None:
                inv_calls.append("notify")

        with mock.patch.object(win_launcher.pc, "BASE_DIR", self.base_dir):
            fake_app._dashboard_engine = _NewEng()
            fake_app._invalidate_caches_for_profile_switch(notify_hud=False)
            self.assertEqual(inv_calls, ["profile:True"])

            inv_calls.clear()
            fake_app._dashboard_engine = _OldEng()
            fake_app._invalidate_caches_for_profile_switch(notify_hud=False)
            self.assertEqual(inv_calls, ["legacy", "notify"])

            # Mirror profile_notice consumed once per key.
            class _FakeMirror:
                state = {
                    "profile_notice": {
                        "key": "profile:77:20002",
                        "kind": "notice",
                        "tag": "账号切换",
                        "hud_text": "已自动切换账号：小号乙",
                    }
                }

            fake_app.mirror = _FakeMirror()
            self.assertTrue(fake_app._consume_mirror_profile_notice())
            self.assertEqual(fake_app.var_scan_status.get(), "已自动切换账号：小号乙")
            self.assertEqual(len(banners), 1)
            self.assertEqual(banners[0]["key"], "profile:77:20002")
            self.assertFalse(fake_app._consume_mirror_profile_notice())
            self.assertEqual(len(banners), 1)

    def test_metadata_only_profile_write_does_not_popup_switch_banner_and_ttl_6s(self) -> None:
        """单号首次由 analyzer 绑定主号（active_profile_id 未变）绝不弹切号气泡；真实切号气泡 6 秒自动收起。"""
        class _DummyCtrl(HUDControllerBase):
            def __init__(self) -> None:
                self._profile_revision = hb.get_profile_revision_safe()
                self._active_profile_id = self._safe_active_profile_id()
                self._active_profile_info = None
                self._last_profile_notice_key = ""
                self._remote_banner_state = None
                self._remote_banner_dismissed_keys = set()
                self._remote_banner_shown_since = {}
                self._last_note_scan_badge = "keep"
                self._last_note_scan_status = "keep"
                self._active_badge_specs = [{"id": "keep"}]
                self._live_scan_sig = ("keep",)
                self.banners: list[dict] = []
                self.changed_events: list[tuple] = []

            def _on_profile_changed(self, prev_pid: str, cur_pid: str, info):
                self.changed_events.append((prev_pid, cur_pid, info))

            def set_remote_update_banner(self, payload):
                super().set_remote_update_banner(payload)
                if isinstance(payload, dict):
                    self.banners.append(dict(payload))

        ctrl = _DummyCtrl()
        self.assertEqual(ctrl._active_profile_id, "default")

        # 模拟完局后 analyzer 首次创建 profiles.json 绑定主号（active_profile_id 仍为 default）
        profile_store.record_seen_profile(
            "115689", "睡饱饱大王", source="analyzer", base_dir=self.base_dir, auto_switch=False
        )
        self.assertFalse(ctrl._sync_profile_state_if_changed({}))
        self.assertEqual(ctrl.banners, [])
        self.assertEqual(ctrl.changed_events, [])
        self.assertEqual(ctrl._last_note_scan_badge, "keep")
        self.assertEqual(ctrl._active_profile_info["display_name"], "睡饱饱大王")

        # 真实切换到副号才弹窗，且携带 6 秒短 TTL 自动收起
        profile_store.record_seen_profile("20002", "小号乙", base_dir=self.base_dir, auto_switch=True)
        self.assertTrue(ctrl._sync_profile_state_if_changed({}))
        self.assertEqual(len(ctrl.banners), 1)
        self.assertEqual(ctrl.banners[0].get("ttl_sec"), 6.0)
        spec_t0, _ = ctrl._resolve_active_remote_banner_spec(now=100.0)
        self.assertIsNotNone(spec_t0)
        spec_t5, _ = ctrl._resolve_active_remote_banner_spec(now=105.5)
        self.assertIsNotNone(spec_t5)
        spec_t7, _ = ctrl._resolve_active_remote_banner_spec(now=106.5)
        self.assertIsNone(spec_t7)


if __name__ == "__main__":
    unittest.main()
