#!/usr/bin/env python3
"""
Slice E 多账号云漫游防串号护栏单测 (tests/test_profile_cloud_sync.py)

覆盖范围：
1. 单账号/主账号与无 `bound_role_id` 的旧云端同步包无缝双向同步；
2. 主账号采集自动写入 `bound_role_id`，并在 `merge_sync_bundle` 中保留；
3. 个人 4 份数据文件动态走 `profile_store.resolve_profile_path`，共享配置保持全局共享；
4. 副账号激活时 `get_profile_sync_guard` 返回隔离告警，`sync_now` / `push_if_enabled` /
   `pull_and_merge_if_enabled` 均零网络、零远端写入、零本地覆写、零共享配置污染；
5. 主账号遇远端不同 `bound_role_id` 时在拉取、409 冲突重试、写回各环节拦截为
   `profile_role_mismatch`（保留双方角色 ID 中文提示），且支持 `allow_role_mismatch=True` 显式放行。
"""

from __future__ import annotations

import http.server
import json
import os
import re
import socketserver
import sys
import tempfile
import threading
import unittest
import urllib.parse
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cloud_sync as cs  # noqa: E402
import profile_store as ps  # noqa: E402

FAST_ITERS = 10_000


class _MockSyncHTTPState:
    def __init__(self):
        self.lock = threading.Lock()
        self.slots: dict[str, dict] = {}
        self.request_log: list[tuple[str, str]] = []
        self.pre_put_hook = None


def _start_mock_sync_server(state: _MockSyncHTTPState):
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_json(self, status: int, data: dict):
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            with state.lock:
                state.request_log.append(("GET", parsed.path))
            if parsed.path != "/api/sync":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            slot = (qs.get("slot") or [""])[0]
            if not re.match(r"^[0-9a-f]{64}$", slot):
                self._send_json(400, {"ok": False, "error": "invalid_slot_id"})
                return
            with state.lock:
                row = state.slots.get(slot)
            if not row:
                self._send_json(404, {"ok": True, "exists": False, "version": 0})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "exists": True,
                    "version": row["version"],
                    "payload_b64": row["payload_b64"],
                    "updated_at": row["updated_at"],
                },
            )

        def do_PUT(self):
            parsed = urllib.parse.urlparse(self.path)
            with state.lock:
                state.request_log.append(("PUT", parsed.path))
            if parsed.path != "/api/sync":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw)
            slot = body.get("slot_id", "")
            base_ver = body.get("base_version", -1)
            payload_b64 = body.get("payload_b64", "")
            with state.lock:
                if callable(state.pre_put_hook):
                    state.pre_put_hook(state, slot, base_ver)
                cur = state.slots.get(slot)
                if base_ver == 0:
                    if cur is not None:
                        self._send_json(
                            409,
                            {
                                "ok": False,
                                "error": "version_conflict",
                                "version": cur["version"],
                                "payload_b64": cur["payload_b64"],
                                "updated_at": cur["updated_at"],
                            },
                        )
                        return
                    new_row = {
                        "version": 1,
                        "payload_b64": payload_b64,
                        "size_bytes": len(payload_b64),
                        "updated_at": "2026-12-28T12:00:00Z",
                    }
                    state.slots[slot] = new_row
                    self._send_json(200, {"ok": True, "version": 1, "size_bytes": len(payload_b64), "updated_at": new_row["updated_at"]})
                    return
                if cur is None or cur["version"] != base_ver:
                    self._send_json(
                        409,
                        {
                            "ok": False,
                            "error": "version_conflict",
                            "version": cur["version"] if cur else 0,
                            "payload_b64": cur["payload_b64"] if cur else "",
                            "updated_at": cur["updated_at"] if cur else "",
                        },
                    )
                    return
                new_ver = cur["version"] + 1
                new_row = {
                    "version": new_ver,
                    "payload_b64": payload_b64,
                    "size_bytes": len(payload_b64),
                    "updated_at": f"2026-12-28T12:00:0{min(9, new_ver)}Z",
                }
                state.slots[slot] = new_row
                self._send_json(200, {"ok": True, "version": new_ver, "size_bytes": len(payload_b64), "updated_at": new_row["updated_at"]})

    class _ReusableTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    srv = _ReusableTCPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


def _write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _make_note_pool(note_id: str, actor_id: int = 1001, score: int = 600) -> dict:
    return {
        "schema_version": 1,
        "own_notes": {
            note_id: {
                "note_id": note_id,
                "actor_id": actor_id,
                "score": score,
                "stat_bonuses": {"101": 10},
                "cap_bonuses": {},
                "last_seen": "12_28___10_00_00___log.txt",
            }
        },
        "borrowed_notes": {},
        "scanned_logs": {"local.log": 1},
    }


def _make_equip_pool(cfg_id: str, lv: int = 10) -> dict:
    return {
        "schema_version": 1,
        "owned_cards": {
            cfg_id: {
                "cfg_id": cfg_id,
                "lv": lv,
                "star": 1,
                "awake": 0,
                "source": "log",
            }
        },
        "scanned_logs": {"local.log": 1},
        "last_edu_supactor": [],
    }


def _make_bundle(
    *,
    note_id: str,
    actor_id: int = 1001,
    score: int = 600,
    equip_id: str = "",
    bound_role_id: str = "",
    updated_at: float = 1_760_000_000.0,
) -> dict:
    bundle: dict = {
        "schema_version": cs.SYNC_BUNDLE_SCHEMA_VERSION,
        "updated_at": updated_at,
        "note_pool": {
            "schema_version": 1,
            "own_notes": _make_note_pool(note_id, actor_id=actor_id, score=score)["own_notes"],
            "borrowed_notes": {},
        },
        "equip_pool": {
            "schema_version": 1,
            "owned_cards": _make_equip_pool(equip_id)["owned_cards"] if equip_id else {},
        },
        "note_overrides": {},
        "equip_overrides": {},
        "preferences": {},
    }
    if bound_role_id:
        bundle["bound_role_id"] = bound_role_id
    return bundle


def _seed_remote_slot(
    state: _MockSyncHTTPState,
    *,
    uid: str,
    passphrase: str,
    bundle: dict,
    version: int = 1,
) -> str:
    keys = cs.derive_sync_keys(uid, passphrase, iterations=FAST_ITERS)
    token = cs.encrypt_sync_payload(bundle, keys.enc_key, keys.mac_key)
    with state.lock:
        state.slots[keys.slot_id] = {
            "version": version,
            "payload_b64": token,
            "size_bytes": len(token),
            "updated_at": "2026-12-28T12:00:00Z",
        }
    return keys.slot_id


def _decrypt_remote_slot(state: _MockSyncHTTPState, *, uid: str, passphrase: str) -> dict:
    keys = cs.derive_sync_keys(uid, passphrase, iterations=FAST_ITERS)
    with state.lock:
        row = state.slots[keys.slot_id]
    return cs.decrypt_sync_payload(row["payload_b64"], keys.enc_key, keys.mac_key)


class TestProfileCloudSync(unittest.TestCase):
    def setUp(self):
        self.state = _MockSyncHTTPState()
        self.srv, self.endpoint = _start_mock_sync_server(self.state)
        self.uid = "888001"
        self.passphrase = "北空-三分-7K9M4X"
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.docs = os.path.join(self.base, "docs")
        os.makedirs(os.path.join(self.docs, f"ob_{self.uid}"), exist_ok=True)
        cs.configure_cloud_sync(
            enabled=True,
            passphrase=self.passphrase,
            endpoint=self.endpoint,
            account_uid_override=self.uid,
            base_dir=self.base,
        )

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def test_single_account_legacy_remote_bundle_syncs_seamlessly(self):
        """单账号（未绑定 primary_role_id）与无 bound_role_id 旧云端包无缝兼容同步。"""
        _write_json(os.path.join(self.base, "data", "note_pool.json"), _make_note_pool("100001", actor_id=1001, score=601))
        _seed_remote_slot(
            self.state,
            uid=self.uid,
            passphrase=self.passphrase,
            bundle=_make_bundle(note_id="100002", actor_id=1002, score=602, equip_id="eq_legacy"),
        )

        # 未记录任何账号前，data/profiles 不应被创建
        guard = cs.get_profile_sync_guard(base_dir=self.base)
        self.assertTrue(guard["allowed"])
        self.assertFalse(guard["blocked_by_profile"])
        self.assertTrue(guard["is_primary"])
        self.assertFalse(os.path.exists(ps.get_profiles_dir(self.base)))

        # 无 bound_role_id 采集包不应包含 bound_role_id 键
        collected = cs.collect_local_sync_bundle(base_dir=self.base)
        self.assertNotIn("bound_role_id", collected)

        res = cs.sync_now(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertTrue(res["ok"], msg=str(res))
        self.assertTrue(res["pulled_remote"])
        self.assertIn("data/note_pool.json", res["written_files"])

        merged_local = _read_json(os.path.join(self.base, "data", "note_pool.json"))
        self.assertIn("100001", merged_local["own_notes"])
        self.assertIn("100002", merged_local["own_notes"])
        self.assertEqual(merged_local["scanned_logs"], {"local.log": 1})
        self.assertFalse(os.path.exists(ps.get_profiles_dir(self.base)))

    def test_primary_embeds_and_merges_bound_role_id(self):
        """主账号采集自动写入 bound_role_id，merge_sync_bundle 按优先级保留。"""
        ps.record_seen_profile("10001", "主号星奈", base_dir=self.base)
        _write_json(os.path.join(self.base, "data", "note_pool.json"), _make_note_pool("200001", actor_id=1001, score=610))

        bundle = cs.collect_local_sync_bundle(base_dir=self.base)
        self.assertEqual(bundle.get("bound_role_id"), "10001")

        # 双方为空 -> 省略 bound_role_id
        merged_empty = cs.merge_sync_bundle(
            _make_bundle(note_id="200010", actor_id=1001, score=611),
            _make_bundle(note_id="200011", actor_id=1002, score=612),
        )
        self.assertNotIn("bound_role_id", merged_empty)

        # 仅远端有 -> 保留远端
        merged_remote = cs.merge_sync_bundle(
            _make_bundle(note_id="200010", actor_id=1001, score=611),
            _make_bundle(note_id="200011", actor_id=1002, score=612, bound_role_id="10001"),
        )
        self.assertEqual(merged_remote.get("bound_role_id"), "10001")

        # 双方都有 -> 保留本机
        merged_both = cs.merge_sync_bundle(
            _make_bundle(note_id="200010", actor_id=1001, score=611, bound_role_id="10001"),
            _make_bundle(note_id="200011", actor_id=1002, score=612, bound_role_id="20002"),
        )
        self.assertEqual(merged_both.get("bound_role_id"), "10001")

        # 完整双向同步后云端密文里必须带有主账号 bound_role_id
        res = cs.sync_now(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertTrue(res["ok"], msg=str(res))
        remote_bundle = _decrypt_remote_slot(self.state, uid=self.uid, passphrase=self.passphrase)
        self.assertEqual(remote_bundle.get("bound_role_id"), "10001")

    def test_unbound_local_accepts_bound_remote_bundle(self):
        """本机主账号尚未登录绑定 role_id 时，拉取带 bound_role_id 的云端包应向后兼容放行。"""
        _write_json(os.path.join(self.base, "data", "note_pool.json"), _make_note_pool("300001", actor_id=1001, score=621))
        _seed_remote_slot(
            self.state,
            uid=self.uid,
            passphrase=self.passphrase,
            bundle=_make_bundle(note_id="300002", actor_id=1002, score=622, bound_role_id="10001"),
        )
        res = cs.pull_and_merge_if_enabled(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertTrue(res["ok"], msg=str(res))
        self.assertTrue(res["merged"])
        notes = _read_json(os.path.join(self.base, "data", "note_pool.json"))["own_notes"]
        self.assertIn("300002", notes)
        self.assertIn("300001", notes)

    def test_secondary_profile_blocks_all_sync_entrypoints_zero_io(self):
        """副账号激活时：零网络请求、零远端写入、零本地覆写、零共享配置污染。"""
        ps.record_seen_profile("10001", "主号", base_dir=self.base)
        ps.record_seen_profile("20002", "小号柠檬", base_dir=self.base, auto_switch=True)

        prim_note_path = os.path.join(self.base, "data", "note_pool.json")
        sec_note_path = ps.resolve_profile_path("note_pool.json", base_dir=self.base)
        self.assertIn(os.path.join("data", "profiles", "20002", "note_pool.json"), sec_note_path)

        _write_json(prim_note_path, _make_note_pool("400001", actor_id=1001, score=631))
        _write_json(sec_note_path, _make_note_pool("400002", actor_id=1002, score=632))
        slot_id = _seed_remote_slot(
            self.state,
            uid=self.uid,
            passphrase=self.passphrase,
            bundle=_make_bundle(note_id="400003", actor_id=1003, score=633, bound_role_id="10001"),
        )
        cfg_before = cs.load_cloud_sync_config(base_dir=self.base)
        with self.state.lock:
            remote_before = dict(self.state.slots[slot_id])
            self.state.request_log.clear()

        guard = cs.get_profile_sync_guard(base_dir=self.base)
        self.assertFalse(guard["allowed"])
        self.assertTrue(guard["blocked_by_profile"])
        self.assertEqual(guard["error_code"], "secondary_profile_isolated")
        self.assertIn("小号柠檬", guard["message"])
        self.assertIn("20002", guard["message"])
        self.assertIn("主账号", guard["message"])

        for fn, kwargs in (
            (cs.sync_now, {}),
            (cs.push_if_enabled, {}),
            (cs.pull_and_merge_if_enabled, {"push_back": False}),
            (cs.pull_and_merge_if_enabled, {"push_back": True}),
        ):
            res = fn(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS, **kwargs)
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("blocked_by_profile"))
            self.assertEqual(res.get("error_code"), "secondary_profile_isolated")
            self.assertIn("小号柠檬", res.get("error", ""))
            self.assertIn("20002", res.get("error", ""))

        # 验证零网络请求、云端未改、主副本地数据未改、共享 config 未被污染
        with self.state.lock:
            self.assertEqual(self.state.request_log, [])
            self.assertEqual(self.state.slots[slot_id], remote_before)
        self.assertEqual(list(_read_json(prim_note_path)["own_notes"].keys()), ["400001"])
        self.assertEqual(list(_read_json(sec_note_path)["own_notes"].keys()), ["400002"])
        cfg_after = cs.load_cloud_sync_config(base_dir=self.base)
        self.assertEqual(cfg_after["last_sync_status"], cfg_before["last_sync_status"])
        self.assertEqual(cfg_after["last_error"], cfg_before["last_error"])

        # 云同步本身关闭时，自动入口应保持 skipped=True 零打扰
        cs.configure_cloud_sync(enabled=False, base_dir=self.base)
        self.assertTrue(cs.push_if_enabled(base_dir=self.base, docs_dir=self.docs).get("skipped"))
        self.assertTrue(cs.pull_and_merge_if_enabled(base_dir=self.base, docs_dir=self.docs).get("skipped"))

    def test_secondary_env_override_also_blocks_sync(self):
        """通过 LQSN_PROFILE 环境变量切到副账号时同样触发隔离拦截。"""
        ps.record_seen_profile("10001", "主号", base_dir=self.base)
        ps.record_seen_profile("30003", "访客号", base_dir=self.base, auto_switch=False)
        with patch.dict(os.environ, {"LQSN_PROFILE": "30003"}):
            res = cs.sync_now(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("blocked_by_profile"))
        self.assertEqual(res.get("error_code"), "secondary_profile_isolated")
        self.assertIn("30003", res["message"])
        with self.state.lock:
            self.assertEqual(self.state.request_log, [])

    def test_dynamic_paths_isolate_personal_files_and_share_hud_config(self):
        """采集与写回始终锁定主号根目录与共享 hud_config，副号激活时直接拦截写回不串号。"""
        ps.record_seen_profile("10001", "主号", base_dir=self.base)
        ps.record_seen_profile("20002", "副号", base_dir=self.base, auto_switch=True)

        shared_hud = os.path.join(self.base, "config", "hud_config.json")
        prim_note = os.path.join(self.base, "data", "note_pool.json")
        sec_note = ps.resolve_profile_path("note_pool.json", profile_id="20002", base_dir=self.base)
        _write_json(shared_hud, {"strategy_name": "training_flow"})
        _write_json(prim_note, _make_note_pool("500001", actor_id=1001, score=641))
        _write_json(os.path.join(self.base, "data", "equip_pool.json"), _make_equip_pool("prim_eq"))
        _write_json(
            os.path.join(self.base, "config", "note_overrides.json"),
            {"overrides": {"500001": {"tag": "main_fav"}}},
        )
        _write_json(
            os.path.join(self.base, "config", "equip_overrides.json"),
            {"overrides": {"prim_eq": {"tag": "main_keep"}}},
        )
        _write_json(sec_note, _make_note_pool("500002", actor_id=1002, score=642))
        _write_json(
            ps.resolve_profile_path("equip_pool.json", profile_id="20002", base_dir=self.base),
            _make_equip_pool("sec_eq"),
        )

        # 1) 即使副号激活，collect_local_sync_bundle 也锁定主号槽位，绝不误采副号库存
        prim_bundle = cs.collect_local_sync_bundle(base_dir=self.base)
        self.assertEqual(list(prim_bundle["note_pool"]["own_notes"].keys()), ["500001"])
        self.assertEqual(list(prim_bundle["equip_pool"]["owned_cards"].keys()), ["prim_eq"])
        self.assertEqual(prim_bundle["note_overrides"]["overrides"]["500001"]["tag"], "main_fav")
        self.assertEqual(prim_bundle["equip_overrides"]["overrides"]["prim_eq"]["tag"], "main_keep")
        self.assertEqual(prim_bundle["preferences"]["hud_config"]["strategy_name"], "training_flow")
        self.assertEqual(prim_bundle.get("bound_role_id"), "10001")

        # 2) 副号激活时直接调用 apply_sync_bundle_to_local 必须被 secondary_profile_isolated 拦截
        incoming = _make_bundle(note_id="500003", actor_id=1003, score=643, equip_id="applied_eq")
        incoming["preferences"] = {"hud_config": {"strategy_name": "score_rush"}}
        blocked_res = cs.apply_sync_bundle_to_local(incoming, base_dir=self.base)
        self.assertFalse(blocked_res["ok"])
        self.assertTrue(blocked_res.get("blocked_by_profile"))
        self.assertEqual(blocked_res.get("error_code"), "secondary_profile_isolated")
        self.assertEqual(blocked_res.get("written"), [])
        self.assertEqual(list(_read_json(prim_note)["own_notes"].keys()), ["500001"])
        self.assertEqual(list(_read_json(sec_note)["own_notes"].keys()), ["500002"])
        self.assertEqual(_read_json(shared_hud)["strategy_name"], "training_flow")

        # 3) 切回主号后写回仅落主号根目录与共享 hud_config，绝不触碰副号目录
        ps.set_active_profile("default", base_dir=self.base)
        apply_res = cs.apply_sync_bundle_to_local(incoming, base_dir=self.base)
        self.assertTrue(apply_res["ok"])
        self.assertIn("data/note_pool.json", apply_res["written"])
        self.assertIn("config/hud_config.json", apply_res["written"])
        self.assertIn("500003", _read_json(prim_note)["own_notes"])
        self.assertEqual(list(_read_json(sec_note)["own_notes"].keys()), ["500002"])
        self.assertEqual(_read_json(shared_hud)["strategy_name"], "score_rush")
        self.assertFalse(os.path.exists(os.path.join(self.base, "data", "profiles", "20002", "hud_config.json")))

    def test_mid_flight_profile_switch_blocks_writeback_to_secondary(self):
        """HTTP 飞行期间触发切到副号时，sync_now / pull_and_merge_if_enabled 写回阶段拦截，绝不污染副号。"""
        ps.record_seen_profile("10001", "主号A", base_dir=self.base)
        ps.record_seen_profile("20002", "副号B", base_dir=self.base, auto_switch=False)

        prim_note = os.path.join(self.base, "data", "note_pool.json")
        sec_note = ps.resolve_profile_path("note_pool.json", profile_id="20002", base_dir=self.base)
        _write_json(prim_note, _make_note_pool("700001", actor_id=1001, score=701))
        _write_json(sec_note, _make_note_pool("700002", actor_id=1002, score=702))
        _seed_remote_slot(
            self.state,
            uid=self.uid,
            passphrase=self.passphrase,
            bundle=_make_bundle(note_id="700003", actor_id=1003, score=703, bound_role_id="10001"),
            version=2,
        )

        # 1) sync_now 期间：云端同步返回前切到副号 20002
        orig_sync_bundle = cs.CloudSyncClient.sync_bundle

        def _sync_then_switch(client_self, *args, **kwargs):
            out = orig_sync_bundle(client_self, *args, **kwargs)
            ps.set_active_profile("20002", base_dir=self.base)
            return out

        cfg_before = cs.load_cloud_sync_config(base_dir=self.base)
        with patch.object(cs.CloudSyncClient, "sync_bundle", _sync_then_switch):
            r_sync = cs.sync_now(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)

        self.assertFalse(r_sync["ok"])
        self.assertTrue(r_sync.get("blocked_by_profile"))
        self.assertEqual(r_sync.get("error_code"), "secondary_profile_isolated")
        self.assertEqual(r_sync.get("written"), [])
        self.assertEqual(list(_read_json(sec_note)["own_notes"].keys()), ["700002"])
        self.assertEqual(list(_read_json(prim_note)["own_notes"].keys()), ["700001"])
        self.assertEqual(
            cs.load_cloud_sync_config(base_dir=self.base).get("last_sync_status"),
            cfg_before.get("last_sync_status"),
        )

        # 2) pull_and_merge_if_enabled 期间：pull_remote 返回前切到副号 20002
        ps.set_active_profile("default", base_dir=self.base)
        orig_pull_remote = cs.CloudSyncClient.pull_remote

        def _pull_then_switch(client_self, *args, **kwargs):
            out = orig_pull_remote(client_self, *args, **kwargs)
            ps.set_active_profile("20002", base_dir=self.base)
            return out

        with patch.object(cs.CloudSyncClient, "pull_remote", _pull_then_switch):
            r_pull = cs.pull_and_merge_if_enabled(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)

        self.assertFalse(r_pull["ok"])
        self.assertTrue(r_pull.get("blocked_by_profile"))
        self.assertEqual(r_pull.get("error_code"), "secondary_profile_isolated")
        self.assertEqual(r_pull.get("written"), [])
        self.assertEqual(list(_read_json(sec_note)["own_notes"].keys()), ["700002"])
        self.assertEqual(list(_read_json(prim_note)["own_notes"].keys()), ["700001"])

    def test_role_mismatch_intercepted_and_override_supported(self):
        """主账号遇不同 bound_role_id 的远端包时拦截；allow_role_mismatch=True 显式放行。"""
        ps.record_seen_profile("10001", "主号A", base_dir=self.base)
        prim_note_path = os.path.join(self.base, "data", "note_pool.json")
        _write_json(prim_note_path, _make_note_pool("600001", actor_id=1001, score=651))
        slot_id = _seed_remote_slot(
            self.state,
            uid=self.uid,
            passphrase=self.passphrase,
            bundle=_make_bundle(note_id="600002", actor_id=1002, score=652, bound_role_id="20002"),
            version=3,
        )
        with self.state.lock:
            remote_before = dict(self.state.slots[slot_id])

        # 1) sync_now 拦截
        r_sync = cs.sync_now(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertFalse(r_sync["ok"])
        self.assertTrue(r_sync.get("blocked_by_profile"))
        self.assertEqual(r_sync.get("error_code"), "profile_role_mismatch")
        self.assertEqual(r_sync.get("local_role_id"), "10001")
        self.assertEqual(r_sync.get("remote_role_id"), "20002")
        self.assertIn("10001", r_sync["message"])
        self.assertIn("20002", r_sync["message"])

        # 2) pull_and_merge_if_enabled 拦截
        r_pull = cs.pull_and_merge_if_enabled(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertFalse(r_pull["ok"])
        self.assertTrue(r_pull.get("blocked_by_profile"))
        self.assertEqual(r_pull.get("error_code"), "profile_role_mismatch")

        # 3) push_if_enabled 遇 409 远端不同 bound_role_id 拦截（未覆盖远端）
        r_push = cs.push_if_enabled(base_dir=self.base, docs_dir=self.docs, iterations=FAST_ITERS)
        self.assertFalse(r_push["ok"])
        self.assertTrue(r_push.get("blocked_by_profile"))
        self.assertEqual(r_push.get("error_code"), "profile_role_mismatch")

        # 4) apply_sync_bundle_to_local 直接调用也拦截
        r_apply = cs.apply_sync_bundle_to_local(
            _make_bundle(note_id="600003", actor_id=1003, score=653, bound_role_id="20002"),
            base_dir=self.base,
        )
        self.assertFalse(r_apply["ok"])
        self.assertTrue(r_apply.get("blocked_by_profile"))
        self.assertEqual(r_apply.get("error_code"), "profile_role_mismatch")
        self.assertEqual(r_apply.get("written"), [])

        # 本地与云端均完好无损
        self.assertEqual(list(_read_json(prim_note_path)["own_notes"].keys()), ["600001"])
        with self.state.lock:
            self.assertEqual(self.state.slots[slot_id], remote_before)
        cfg_after_block = cs.load_cloud_sync_config(base_dir=self.base)
        self.assertEqual(cfg_after_block["last_sync_status"], "profile_role_mismatch")

        # 5) 显式 allow_role_mismatch=True 放行并保留本机主账号 bound_role_id
        r_force = cs.sync_now(
            base_dir=self.base,
            docs_dir=self.docs,
            iterations=FAST_ITERS,
            allow_role_mismatch=True,
        )
        self.assertTrue(r_force["ok"], msg=str(r_force))
        merged_notes = _read_json(prim_note_path)["own_notes"]
        self.assertIn("600001", merged_notes)
        self.assertIn("600002", merged_notes)
        remote_after = _decrypt_remote_slot(self.state, uid=self.uid, passphrase=self.passphrase)
        self.assertEqual(remote_after.get("bound_role_id"), "10001")


if __name__ == "__main__":
    unittest.main()
