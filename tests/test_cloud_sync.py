#!/usr/bin/env python3
"""
P2 零知识云漫游引擎与 Cloudflare Worker `/api/sync` 综合单测 (tests/test_cloud_sync.py)

覆盖范围：
1. 口令生成与规范化（全角横杠/全角数字/多余空格兼容）；
2. 账号锚点探测 (`Documents/ob_<uid>`) 与配置持久化/脱敏；
3. PBKDF2-HMAC-SHA256 域分离派生（UID/口令雪崩与拼接防碰撞）；
4. SHA-256 CTR + Encrypt-then-MAC 加解密往返、任意字节篡改/错口令必抛 CloudSyncAuthError、128 KB 拦截；
5. 三层真值 CRDT 合并（笔记精度不降级 + 物理指纹原地升格 + 借用双桶并集 + 软归档协调 + 器材取高与盘点权威 + 覆写 LWW 与删除墓碑防复活 + 路径脱敏）；
6. 本地 http.server 端到端同步（404 建槽、200 拉取合并、409 乐观锁冲突自动解密合并重试、默认关闭零网络、异常优雅降级）；
7. 若系统装有 node，通过 subprocess 真实执行 packaging/worker/index.js ESM 测试（GET/PUT/404/409/413/429/503/CORS）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cloud_sync as cs  # noqa: E402
import equipment_advisor as ea  # noqa: E402
import note_advisor as na  # noqa: E402

# 测试内用轻量迭代加速大多数往返用例（同时有专门测试验证默认 200_000 次迭代）
FAST_ITERS = 10_000


class _MockSyncHTTPState:
    """线程安全的本地 /api/sync 模拟服务端状态（支持 404/200/409 冲突注入）。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.slots: dict[str, dict] = {}
        self.request_log: list[tuple[str, str]] = []
        # 可选钩子：在某次 PUT 前自动抢先写入另一端数据制造真实 409 竞态冲突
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
            if len(payload_b64.encode("ascii")) > cs.MAX_SYNC_PAYLOAD_BYTES:
                self._send_json(413, {"ok": False, "error": "payload_too_large"})
                return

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
                        "updated_at": "2026-11-29T12:00:00Z",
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
                    "updated_at": f"2026-11-29T12:00:0{min(9, new_ver)}Z",
                }
                state.slots[slot] = new_row
                self._send_json(200, {"ok": True, "version": new_ver, "size_bytes": len(payload_b64), "updated_at": new_row["updated_at"]})

    class _ReusableTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    srv = _ReusableTCPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


class TestPassphraseAndAccountAnchor(unittest.TestCase):
    def test_generate_and_normalize_passphrase(self):
        samples = {cs.generate_passphrase() for _ in range(20)}
        self.assertGreater(len(samples), 5)
        for p in samples:
            parts = p.split("-")
            self.assertEqual(len(parts), 3)
            self.assertIn(parts[0], cs.PASSPHRASE_PREFIX_WORDS)
            self.assertIn(parts[1], cs.PASSPHRASE_ACTION_WORDS)
            self.assertRegex(parts[2], r"^[2-9A-HJ-KM-NP-Z]{6}$")

        self.assertEqual(
            cs.normalize_passphrase("  北空 － 三分 — ８４２１  "),
            "北空-三分-8421",
        )
        self.assertEqual(
            cs.normalize_passphrase("\u3000伊澄–绝杀−1234\t"),
            "伊澄-绝杀-1234",
        )
        self.assertEqual(cs.normalize_passphrase("   "), "")

    def test_detect_account_uid_explicit_and_latest_ob_dir(self):
        self.assertEqual(cs.detect_account_uid(explicit_uid="ob_99887766"), "99887766")
        self.assertEqual(cs.detect_account_uid(explicit_uid=" 123456 "), "123456")
        self.assertIsNone(cs.detect_account_uid(explicit_uid="../escape"))

        with tempfile.TemporaryDirectory() as tmp:
            # 空目录返回 None
            self.assertIsNone(cs.detect_account_uid(docs_dir=tmp))
            self.assertIsNone(cs.detect_account_uid(docs_dir=os.path.join(tmp, "nonexistent")))

            ob_old = os.path.join(tmp, "ob_10001")
            ob_new = os.path.join(tmp, "ob_20002")
            os.makedirs(ob_old)
            os.makedirs(ob_new)
            old_file = os.path.join(ob_old, "new_supactor.json")
            new_file = os.path.join(ob_new, "last_edu_supactor_1.json")
            with open(old_file, "w", encoding="utf-8") as f:
                f.write("{}")
            with open(new_file, "w", encoding="utf-8") as f:
                f.write("[]")
            os.utime(old_file, (1_700_000_000, 1_700_000_000))
            os.utime(ob_old, (1_700_000_000, 1_700_000_000))
            os.utime(new_file, (1_750_000_000, 1_750_000_000))
            os.utime(ob_new, (1_750_000_000, 1_750_000_000))

            self.assertEqual(cs.detect_account_uid(docs_dir=tmp), "20002")

            # 更新旧账号目录下的子文件后应优先选最新活跃目录
            os.utime(old_file, (1_760_000_000, 1_760_000_000))
            self.assertEqual(cs.detect_account_uid(docs_dir=tmp), "10001")

    def test_config_persistence_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config", "cloud_sync.json")
            default_cfg = cs.load_cloud_sync_config(config_path=cfg_path, base_dir=tmp)
            self.assertFalse(default_cfg["enabled"])
            self.assertEqual(default_cfg["last_sync_version"], 0)

            saved = cs.configure_cloud_sync(
                enabled=True,
                passphrase=" 北空 － 三分 — ８４２１ ",
                endpoint="https://example.workers.dev",
                account_uid_override="ob_123456789",
                config_path=cfg_path,
                base_dir=tmp,
            )
            self.assertTrue(saved["enabled"])
            self.assertEqual(saved["passphrase"], "北空-三分-8421")
            self.assertEqual(saved["endpoint"], "https://example.workers.dev/api/sync")
            self.assertEqual(saved["account_uid_override"], "123456789")
            self.assertTrue(saved["device_id"])

            sanitized = cs.get_sanitized_cloud_sync_config(config_path=cfg_path, base_dir=tmp)
            self.assertTrue(sanitized["passphrase_configured"])
            self.assertNotIn("passphrase", sanitized)
            self.assertNotIn("account_uid_override", sanitized)
            self.assertEqual(sanitized["account_uid_hint"], "ob_***6789")


class TestZeroKnowledgeCrypto(unittest.TestCase):
    def test_pbkdf2_domain_separation_and_collision_resistance(self):
        k1 = cs.derive_sync_keys("1008611", "北空-三分-8421")  # 验证默认 200,000 次迭代
        k1_again = cs.derive_sync_keys("ob_1008611", "北空 － 三分 — ８４２１")
        self.assertEqual(k1, k1_again)
        self.assertRegex(k1.slot_id, r"^[0-9a-f]{64}$")
        self.assertEqual(len(k1.enc_key), 32)
        self.assertEqual(len(k1.mac_key), 32)
        self.assertNotEqual(k1.enc_key, k1.mac_key)
        self.assertNotEqual(k1.slot_id, k1.enc_key.hex())
        self.assertNotEqual(k1.slot_id, k1.mac_key.hex())

        # 不同 UID / 不同口令 / 拼接边界不碰撞
        ka = cs.derive_sync_keys("12", "34", iterations=FAST_ITERS)
        kb = cs.derive_sync_keys("1", "234", iterations=FAST_ITERS)
        kc = cs.derive_sync_keys("12", "35", iterations=FAST_ITERS)
        self.assertNotEqual(ka.slot_id, kb.slot_id)
        self.assertNotEqual(ka.enc_key, kb.enc_key)
        self.assertNotEqual(ka.mac_key, kb.mac_key)
        self.assertNotEqual(ka.slot_id, kc.slot_id)
        self.assertNotEqual(ka.enc_key, kc.enc_key)

    def test_ctr_hmac_roundtrip_tamper_wrong_pass_and_size_limit(self):
        keys = cs.derive_sync_keys("888888", "樱海-绝杀-9527", iterations=FAST_ITERS)
        wrong_keys = cs.derive_sync_keys("888888", "樱海-绝杀-9528", iterations=FAST_ITERS)
        payload = {
            "schema_version": 1,
            "note_pool": {"own_notes": {"123": {"actor_name": "早濑", "score": 612}}},
            "equip_pool": {"owned_cards": {"11004": {"name": "口哨", "level": 50}}},
        }
        tok1 = cs.encrypt_sync_payload(payload, keys.enc_key, keys.mac_key)
        tok2 = cs.encrypt_sync_payload(payload, keys.enc_key, keys.mac_key)
        self.assertNotEqual(tok1, tok2)  # 随机 16-byte nonce 语义安全
        self.assertEqual(cs.decrypt_sync_payload(tok1, keys.enc_key, keys.mac_key), payload)
        self.assertEqual(cs.decrypt_sync_payload(tok2, keys.enc_key, keys.mac_key), payload)

        # 错口令必抛 CloudSyncAuthError
        with self.assertRaises(cs.CloudSyncAuthError):
            cs.decrypt_sync_payload(tok1, wrong_keys.enc_key, wrong_keys.mac_key)

        # 篡改帧首版本字节、nonce、密文体、MAC 任意字节必抛 CloudSyncAuthError
        frame = bytearray(base64.b64decode(tok1))
        for idx in (0, 5, 20, len(frame) - 1):
            tampered = bytearray(frame)
            tampered[idx] ^= 0x01
            bad_tok = base64.b64encode(bytes(tampered)).decode("ascii")
            with self.assertRaises(cs.CloudSyncAuthError, msg=f"offset {idx} tamper must fail MAC"):
                cs.decrypt_sync_payload(bad_tok, keys.enc_key, keys.mac_key)

        # 非法格式与不支持协议版本（合法 MAC 签名 version=99）抛 CloudSyncFormatError
        with self.assertRaises(cs.CloudSyncFormatError):
            cs.decrypt_sync_payload("!!!not_base64!!!", keys.enc_key, keys.mac_key)
        with self.assertRaises(cs.CloudSyncFormatError):
            cs.decrypt_sync_payload(base64.b64encode(b"short").decode("ascii"), keys.enc_key, keys.mac_key)

        v99_body = bytes([99]) + os.urandom(16) + b"dummy_cipher"
        v99_mac = hmac.new(keys.mac_key, v99_body, hashlib.sha256).digest()
        v99_tok = base64.b64encode(v99_body + v99_mac).decode("ascii")
        with self.assertRaises(cs.CloudSyncFormatError):
            cs.decrypt_sync_payload(v99_tok, keys.enc_key, keys.mac_key)

        # 超过 128 KB 的不可压缩数据被强拦截
        huge_random = base64.b64encode(os.urandom(110 * 1024)).decode("ascii")
        with self.assertRaises(cs.CloudSyncPayloadTooLargeError):
            cs.encrypt_sync_payload({"blob": huge_random}, keys.enc_key, keys.mac_key)

        with self.assertRaises(cs.CloudSyncPayloadTooLargeError):
            cs.decrypt_sync_payload("A" * (cs.MAX_SYNC_PAYLOAD_BYTES + 4), keys.enc_key, keys.mac_key)


class TestCRDTMergeEngine(unittest.TestCase):
    def test_note_precision_no_downgrade_promotion_borrow_union_and_soft_archive(self):
        local_bundle = {
            "schema_version": 1,
            "updated_at": 1000.0,
            "note_pool": {
                "owned_actors": [1010, 1020],
                "own_notes": {
                    # 日志真值（含背面专属契合与完整技能）
                    "777001": {
                        "note_id": 777001,
                        "actor_id": 1010,
                        "actor_name": "早濑",
                        "rank": 7,
                        "score": 615,
                        "entry_num": 15,
                        "last_seen": "11_29___10_00_00___log.txt",
                        "harmony_targets": {"1007": 3},
                        "harmony_star": 3,
                        "stat_bonuses": {"101": 63, "105": 42},
                        "cap_bonuses": {"101": 30},
                        "skill_entries": [{"name": "三分连射", "star": 3}],
                        "special_entries": [["神射手", 3, 4]],
                        "top_entries_str": "闪堂契合★★★ / 投射+63",
                    },
                    # 本地仅视觉扫描的卡（远端有日志真值，合并后应被远端原地升格，绝不克隆）
                    "v_own_1020_580": {
                        "note_id": "v_own_1020_580",
                        "actor_id": 1020,
                        "actor_name": "佐久间",
                        "rank": 7,
                        "score": 580,
                        "source": "visual_scan",
                        "last_seen": "visual_11_28_09_00",
                        "stat_bonuses": {"103": 50},
                        "cap_bonuses": {"103": 20},
                        "top_entries_str": "视觉扫描正面",
                    },
                },
                "borrowed_notes": {
                    "888001": {
                        "note_id": 888001,
                        "actor_id": 1007,
                        "actor_name": "闪堂",
                        "rank": 7,
                        "score": 640,
                        "friend": "大佬A",
                        "last_seen": "11_29___09_00_00___log.txt",
                        "borrow_sources": ["friend"],
                        "harmony_targets": {"1010": 3},
                        "seen_at": 1500.0,
                        "soft_archived_at": 1200.0,
                    },
                },
            },
        }
        remote_bundle = {
            "schema_version": 1,
            "updated_at": 1100.0,
            "note_pool": {
                "owned_actors": [1010, 1046],
                "own_notes": {
                    # 远端只有视觉扫到的同一张 777001（无背面词条），绝不能降级覆盖本地日志真值！
                    "v_own_1010_615": {
                        "note_id": "v_own_1010_615",
                        "actor_id": 1010,
                        "actor_name": "早濑",
                        "rank": 7,
                        "score": 615,
                        "source": "visual_scan",
                        "last_seen": "visual_11_29_12_00",
                        "stat_bonuses": {"101": 63, "105": 42},
                        "cap_bonuses": {"101": 30},
                        "top_entries_str": "视觉扫描正面",
                    },
                    # 远端日志真值：应原地升格本地 v_own_1020_580
                    "777002": {
                        "note_id": 777002,
                        "actor_id": 1020,
                        "actor_name": "佐久间",
                        "rank": 7,
                        "score": 580,
                        "entry_num": 14,
                        "last_seen": "11_29___11_30_00___log.txt",
                        "harmony_targets": {"1046": 2},
                        "harmony_star": 2,
                        "stat_bonuses": {"103": 50},
                        "cap_bonuses": {"103": 20},
                        "skill_entries": [{"name": "铁壁防守", "star": 2}],
                    },
                },
                "borrowed_notes": {
                    # 远端在协会桶扫描到同一张大佬A的笔记
                    "v_borrow_大佬A_1007_640": {
                        "note_id": "v_borrow_大佬A_1007_640",
                        "actor_id": 1007,
                        "actor_name": "闪堂",
                        "rank": 7,
                        "score": 640,
                        "friend": "大佬A",
                        "source": "visual_scan",
                        "last_seen": "visual_11_29_13_00",
                        "borrow_sources": ["guild"],
                        "soft_archived_at": 1300.0,
                        "miss_count": 2,
                    },
                },
            },
        }

        merged = cs.merge_sync_bundle(local_bundle, remote_bundle)
        own = merged["note_pool"]["own_notes"]
        bor = merged["note_pool"]["borrowed_notes"]

        # 精确 2 张卡，无 v_ 克隆分身
        self.assertEqual(set(own.keys()), {"777001", "777002"})
        self.assertEqual(own["777001"]["harmony_targets"], {"1007": 3})
        self.assertEqual(own["777001"]["skill_entries"], [{"name": "三分连射", "star": 3}])
        self.assertEqual(own["777001"]["top_entries_str"], "闪堂契合★★★ / 投射+63")
        self.assertEqual(own["777002"]["harmony_targets"], {"1046": 2})

        # 借用卡升格保留日志真值 + borrow_sources 并集 + 更晚 seen_at 解除软归档
        self.assertEqual(set(bor.keys()), {"888001"})
        self.assertEqual(bor["888001"]["borrow_sources"], ["friend", "guild"])
        self.assertEqual(bor["888001"]["harmony_targets"], {"1010": 3})
        self.assertFalse(bor["888001"].get("soft_archived", False))
        self.assertEqual(merged["note_pool"]["owned_actors"], [1010, 1020, 1046])

    def test_equip_pool_truth_priority_higher_stats_and_authoritative_sweep(self):
        local_bundle = {
            "updated_at": 1000.0,
            "equip_pool": {
                "schema_version": 2,
                "last_authoritative_sweep_mtime": 1000.0,
                "owned_cards": {
                    # 本地为视觉扫入，突破和等级较低
                    "11004": {
                        "card_id": 0,
                        "cfg_id": 11004,
                        "name": "口哨",
                        "level": 40,
                        "break_level": 2,
                        "awake_level": 1,
                        "source": "visual_scan",
                        "visual_seen_at": 1000.0,
                    },
                    # 本地旧幽灵卡（早于远端新盘点时间戳 2000.0，应被远端新盘点核销）
                    "11099": {
                        "card_id": 999999,
                        "cfg_id": 11099,
                        "name": "已分解旧卡",
                        "level": 50,
                        "break_level": 4,
                        "awake_level": 0,
                        "visual_seen_at": 900.0,
                    },
                    # 本地刚抽到的新卡（观测时间戳 2500.0 > 远端盘点 2000.0，绝不能误删！）
                    "12005": {
                        "card_id": 555555,
                        "cfg_id": 12005,
                        "name": "新抽SSR",
                        "level": 1,
                        "break_level": 0,
                        "awake_level": 0,
                        "visual_seen_at": 2500.0,
                    },
                },
            },
        }
        remote_bundle = {
            "updated_at": 2000.0,
            "equip_pool": {
                "schema_version": 2,
                "last_authoritative_sweep_mtime": 2000.0,
                "authoritative_sweep_owned_ids": ["11004"],
                "owned_cards": {
                    # 远端有日志真实 card_id 且等级/突破更高
                    "11004": {
                        "card_id": 724028416671220,
                        "cfg_id": 11004,
                        "name": "口哨",
                        "level": 50,
                        "break_level": 4,
                        "awake_level": 0,
                        "visual_seen_at": 2000.0,
                    },
                },
            },
        }

        merged = cs.merge_sync_bundle(local_bundle, remote_bundle)
        owned = merged["equip_pool"]["owned_cards"]

        # 11004 升格为日志真值，level/break 取高(50/4)，awake 取本地更高值(1)
        self.assertIn("11004", owned)
        self.assertEqual(owned["11004"]["card_id"], 724028416671220)
        self.assertNotEqual(owned["11004"].get("source"), "visual_scan")
        self.assertEqual(owned["11004"]["level"], 50)
        self.assertEqual(owned["11004"]["break_level"], 4)
        self.assertEqual(owned["11004"]["awake_level"], 1)

        # 旧幽灵 11099 被远端更新盘点核销；晚于盘点的新卡 12005 保留
        self.assertNotIn("11099", owned)
        self.assertIn("12005", owned)
        self.assertEqual(merged["equip_pool"]["last_authoritative_sweep_mtime"], 2000.0)

    def test_overrides_lww_tombstones_no_resurrection_and_schema_compat(self):
        # 旧端仍有某条手动借用笔记覆写与某条器材覆写
        old_device = {
            "updated_at": 1000.0,
            "note_pool": {
                "own_notes": {
                    "5001": {"note_id": 5001, "actor_id": 1001, "score": 550, "last_seen": "11_28___10_00_00___log.txt"},
                },
                "archived_ids": ["5001"],
            },
            "note_overrides": {
                "archived_own_note_ids": ["5001"],
                "archived_borrow_note_ids": [],
                "manual_borrow_overrides": {
                    "90001": {"note_id": 90001, "actor_id": 1033, "score": 479, "friend": "Sinlem", "_updated_at": 1000.0},
                },
                "archived_snapshots": {},
            },
            "equip_overrides": {
                "owned_overrides": {
                    "11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 1, "_updated_at": 1000.0},
                    "11004": {"cfg_id": 11004, "level": 45, "break_level": 3, "awake_level": 0, "_updated_at": 1000.0},
                },
                "excluded_cfg_ids": ["11008"],
            },
        }
        # 新端：1) 撤销归档 5001；2) 删除 manual_borrow_overrides[90001]；3) 删除器材覆写 11002；4) 升级器材覆写 11004；5) 清除排除 11008
        new_device = {
            "updated_at": 2000.0,
            "note_pool": {
                "own_notes": {
                    "5001": {"note_id": 5001, "actor_id": 1001, "score": 550, "last_seen": "11_28___10_00_00___log.txt"},
                },
                "archived_ids": [],
            },
            "note_overrides": {
                "archived_own_note_ids": [],
                "archived_borrow_note_ids": [],
                "manual_borrow_overrides": {
                    "90001": {"_updated_at": 2000.0, "_deleted": True},
                },
                "_lww_meta": {
                    "archived_own": {"5001": {"_updated_at": 2000.0, "_deleted": True}},
                },
            },
            "equip_overrides": {
                "owned_overrides": {
                    "11002": {"_updated_at": 2000.0, "_deleted": True},
                    "11004": {"cfg_id": 11004, "level": 50, "break_level": 4, "awake_level": 2, "_updated_at": 2000.0},
                },
                "excluded_cfg_ids": [],
                "_lww_meta": {
                    "11008": {"mode": "cleared", "_updated_at": 2000.0, "_deleted": True},
                },
            },
        }

        merged = cs.merge_sync_bundle(old_device, new_device)

        # 5001 撤销归档成功且不被旧端 archived_ids 误杀
        self.assertNotIn("5001", merged["note_overrides"]["archived_own_note_ids"])
        self.assertIn("5001", merged["note_pool"]["own_notes"])
        # 90001 已删除不复活，且保留墓碑
        self.assertNotIn("90001", merged["note_overrides"]["manual_borrow_overrides"])
        self.assertTrue(merged["note_overrides"]["_lww_meta"]["manual_borrow"]["90001"]["_deleted"])
        # 11002 与 11008 已删除不复活；11004 更新到新练度
        self.assertNotIn("11002", merged["equip_overrides"]["owned_overrides"])
        self.assertNotIn("11008", merged["equip_overrides"]["excluded_cfg_ids"])
        self.assertEqual(merged["equip_overrides"]["owned_overrides"]["11004"]["awake_level"], 2)

        # 再次与旧端合并，墓碑继续压制，永不复活！
        merged_again = cs.merge_sync_bundle(merged, old_device)
        self.assertNotIn("90001", merged_again["note_overrides"]["manual_borrow_overrides"])
        self.assertNotIn("11002", merged_again["equip_overrides"]["owned_overrides"])
        self.assertNotIn("11008", merged_again["equip_overrides"]["excluded_cfg_ids"])

        # 验证落盘后 100% 兼容真实 note_advisor 与 equipment_advisor 读取函数
        with tempfile.TemporaryDirectory() as tmp:
            cs.apply_sync_bundle_to_local(merged_again, base_dir=tmp)
            with patch.object(na, "NOTE_OVERRIDES_FILE", os.path.join(tmp, "config", "note_overrides.json")):
                raw_no = na._load_note_overrides_raw()
                self.assertEqual(raw_no["archived_own_note_ids"], [])
                self.assertEqual(raw_no["manual_borrow_overrides"], {})
            with patch.object(ea, "EQUIP_OVERRIDES_FILE", os.path.join(tmp, "config", "equip_overrides.json")):
                raw_eo = ea.load_equip_overrides()
                self.assertEqual(list(raw_eo["owned_overrides"].keys()), ["11004"])
                self.assertEqual(raw_eo["excluded_cfg_ids"], [])

    def test_preferences_strip_paths_and_secrets(self):
        dirty_prefs = {
            "_updated_at": 1500.0,
            "hud_config": {
                "diegetic_mode": False,
                "auto_check_updates": True,
                "theme": "midnight",
                "focus": {
                    "stat": 101,
                    "bonus": 1.25,
                    "local_path": "/home/alice/secret",
                },
                "game_dir": "C:\\Games\\LQSN",
                "log_dir": "/Users/bob/Logs",
                "strategy_name": "C:\\Users\\Evil\\hack.json",
                "github_token": "ghp_1234567890abcdef",
                "account_uid": "999999",
            },
        }
        safe = cs.extract_safe_preferences(dirty_prefs)
        hud = safe["hud_config"]
        self.assertFalse(hud["diegetic_mode"])
        self.assertTrue(hud["auto_check_updates"])
        self.assertEqual(hud["theme"], "midnight")
        self.assertEqual(hud["focus"], {"stat": 101, "bonus": 1.25})
        self.assertNotIn("game_dir", hud)
        self.assertNotIn("log_dir", hud)
        self.assertNotIn("strategy_name", hud)
        self.assertNotIn("github_token", hud)
        self.assertNotIn("account_uid", hud)
        dumped = json.dumps(safe, ensure_ascii=False)
        for forbidden in ("C:\\", "/home/", "/Users/", "ghp_", "999999"):
            self.assertNotIn(forbidden, dumped)


class TestEndToEndHTTPClient(unittest.TestCase):
    def setUp(self):
        self.state = _MockSyncHTTPState()
        self.server, self.base_url = _start_mock_sync_server(self.state)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _prepare_device(self, root: str, uid: str, *, enabled: bool = True, passphrase: str = "北空-三分-8421"):
        docs = os.path.join(root, "Documents")
        os.makedirs(os.path.join(docs, f"ob_{uid}"), exist_ok=True)
        os.makedirs(os.path.join(root, "data"), exist_ok=True)
        os.makedirs(os.path.join(root, "config"), exist_ok=True)
        cs.configure_cloud_sync(
            enabled=enabled,
            passphrase=passphrase,
            endpoint=self.base_url,
            base_dir=root,
        )
        return docs

    def test_disabled_by_default_skips_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = self._prepare_device(tmp, "55001", enabled=False)
            r1 = cs.push_if_enabled(base_dir=tmp, docs_dir=docs, iterations=FAST_ITERS)
            r2 = cs.pull_and_merge_if_enabled(base_dir=tmp, docs_dir=docs, iterations=FAST_ITERS)
            self.assertTrue(r1["ok"] and r1["skipped"])
            self.assertTrue(r2["ok"] and r2["skipped"])
            self.assertEqual(self.state.request_log, [])

    def test_full_two_device_sync_and_409_conflict_auto_merge_retry(self):
        uid = "889900"
        passphrase = "苍骑-绝杀-4321"
        with tempfile.TemporaryDirectory() as dev_a, tempfile.TemporaryDirectory() as dev_b:
            docs_a = self._prepare_device(dev_a, uid, enabled=True, passphrase=passphrase)
            docs_b = self._prepare_device(dev_b, uid, enabled=True, passphrase=passphrase)

            # 设备 A 初始化笔记与器材数据，并带本机 scanned_logs
            with open(os.path.join(dev_a, "data", "note_pool.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_actors": [1010],
                        "own_notes": {
                            "10001": {"note_id": 10001, "actor_id": 1010, "score": 605, "last_seen": "11_29___01_00_00___log.txt"},
                        },
                        "borrowed_notes": {},
                        "scanned_logs": {"local_a_log.txt": {"size": 123}},
                    },
                    f,
                )
            with open(os.path.join(dev_a, "data", "equip_pool.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 2,
                        "owned_cards": {
                            "11004": {"card_id": 9001, "cfg_id": 11004, "name": "口哨", "level": 50, "break_level": 4, "awake_level": 1},
                        },
                        "borrowed_cards": {},
                        "scanned_logs": {"local_a_log.txt": {"size": 123}},
                    },
                    f,
                )

            # 1. 设备 A 首次同步（服务端 404 -> PUT base_version=0 -> version=1）
            res_a1 = cs.sync_now(base_dir=dev_a, docs_dir=docs_a, iterations=FAST_ITERS)
            self.assertTrue(res_a1["ok"], res_a1)
            self.assertEqual(res_a1["version"], 1)

            # 确认云端只存密文，不包含任何明文字符或原始 UID
            self.assertEqual(len(self.state.slots), 1)
            slot_key, stored_row = next(iter(self.state.slots.items()))
            self.assertNotIn(uid, slot_key)
            self.assertNotIn("口哨", stored_row["payload_b64"])
            self.assertNotIn("local_a_log.txt", stored_row["payload_b64"])

            # 2. 设备 B 启动拉取合并（200），保留自身本地 scanned_logs
            with open(os.path.join(dev_b, "data", "note_pool.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_actors": [1046],
                        "own_notes": {
                            "20002": {"note_id": 20002, "actor_id": 1046, "score": 620, "last_seen": "11_29___02_00_00___log.txt"},
                        },
                        "borrowed_notes": {},
                        "scanned_logs": {"local_b_only.txt": {"size": 456}},
                    },
                    f,
                )
            res_b1 = cs.pull_and_merge_if_enabled(base_dir=dev_b, docs_dir=docs_b, iterations=FAST_ITERS)
            self.assertTrue(res_b1["ok"], res_b1)
            self.assertTrue(res_b1["merged"])
            self.assertEqual(res_b1["version"], 1)

            with open(os.path.join(dev_b, "data", "note_pool.json"), "r", encoding="utf-8") as f:
                np_b = json.load(f)
            self.assertEqual(set(np_b["own_notes"].keys()), {"10001", "20002"})
            self.assertEqual(np_b["scanned_logs"], {"local_b_only.txt": {"size": 456}})

            # 3. 注入真实 409 竞态冲突：当设备 B 准备以 base_version=1 推送时，服务端抢先被另一端推到 version=2（含笔记 30003）
            keys = cs.derive_sync_keys(uid, passphrase, iterations=FAST_ITERS)
            injected = {"done": False}

            def _inject_conflict(st, slot, base_ver):
                if not injected["done"] and base_ver == 1:
                    injected["done"] = True
                    concurrent_bundle = {
                        "schema_version": 1,
                        "updated_at": time.time(),
                        "note_pool": {
                            "owned_actors": [1007],
                            "own_notes": {
                                "30003": {"note_id": 30003, "actor_id": 1007, "score": 635, "last_seen": "11_29___03_00_00___log.txt"},
                            },
                            "borrowed_notes": {},
                        },
                        "equip_pool": {"schema_version": 2, "owned_cards": {}, "borrowed_cards": {}},
                        "note_overrides": {},
                        "equip_overrides": {},
                        "preferences": {"hud_config": {"theme": "sunset"}, "_updated_at": time.time() + 10},
                    }
                    tok = cs.encrypt_sync_payload(concurrent_bundle, keys.enc_key, keys.mac_key)
                    st.slots[slot] = {
                        "version": 2,
                        "payload_b64": tok,
                        "size_bytes": len(tok),
                        "updated_at": "2026-11-29T12:00:02Z",
                    }

            self.state.pre_put_hook = _inject_conflict

            res_b2 = cs.push_if_enabled(base_dir=dev_b, docs_dir=docs_b, iterations=FAST_ITERS)
            self.assertTrue(res_b2["ok"], res_b2)
            self.assertEqual(res_b2["conflicts_resolved"], 1)
            self.assertEqual(res_b2["version"], 3)

            # 校验 3 份笔记（10001 + 20002 + 30003）与并发端偏好全部无损收敛落盘！
            with open(os.path.join(dev_b, "data", "note_pool.json"), "r", encoding="utf-8") as f:
                np_b_final = json.load(f)
            self.assertEqual(set(np_b_final["own_notes"].keys()), {"10001", "20002", "30003"})
            with open(os.path.join(dev_b, "config", "hud_config.json"), "r", encoding="utf-8") as f:
                hud_b = json.load(f)
            self.assertEqual(hud_b.get("theme"), "sunset")

    def test_network_error_and_wrong_passphrase_graceful_degradation(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = self._prepare_device(tmp, "771122", enabled=True, passphrase="北空-三分-1111")
            # 先正常写入云端
            ok_res = cs.sync_now(base_dir=tmp, docs_dir=docs, iterations=FAST_ITERS)
            self.assertTrue(ok_res["ok"])

            # 换错口令访问同一槽位：构造客户端模拟被篡改/错密文场景，用另一口令直接测试解密错误降级
            slot = cs.derive_sync_keys("771122", "北空-三分-1111", iterations=FAST_ITERS).slot_id
            # 往错口令对应槽位塞入非匹配密文
            wrong_keys = cs.derive_sync_keys("771122", "北空-三分-2222", iterations=FAST_ITERS)
            self.state.slots[wrong_keys.slot_id] = dict(self.state.slots[slot])
            auth_res = cs.sync_now(
                base_dir=tmp,
                docs_dir=docs,
                passphrase="北空-三分-2222",
                iterations=FAST_ITERS,
            )
            self.assertFalse(auth_res["ok"])
            self.assertEqual(auth_res["error_type"], "auth")

            # 网络不可达优雅降级，不抛未捕获异常
            net_res = cs.sync_now(
                base_dir=tmp,
                docs_dir=docs,
                endpoint="http://127.0.0.1:1/api/sync",
                timeout_sec=1.0,
                iterations=FAST_ITERS,
            )
            self.assertFalse(net_res["ok"])
            self.assertEqual(net_res["error_type"], "network")


class TestCloudflareWorkerSyncESM(unittest.TestCase):
    def test_worker_sync_endpoints_with_real_node_esm(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("系统未安装 node，跳过 packaging/worker/index.js 真实 ESM 执行测试")

        # 用 Python 端真实加密一帧密文，验证跨语言 Worker 盲存后能原样解密
        keys = cs.derive_sync_keys("998877", "晴空-扣篮-7788", iterations=FAST_ITERS)
        sample_payload = {"schema_version": 1, "note_pool": {"own_notes": {"42": {"score": 666}}}}
        real_cipher_v1 = cs.encrypt_sync_payload(sample_payload, keys.enc_key, keys.mac_key)
        real_cipher_v2 = cs.encrypt_sync_payload(
            {"schema_version": 1, "note_pool": {"own_notes": {"42": {"score": 688}}}},
            keys.enc_key,
            keys.mac_key,
        )

        worker_js_path = os.path.join(ROOT_DIR, "packaging", "worker", "index.js")
        if not os.path.isfile(worker_js_path):
            worker_js_path = os.path.join(ROOT_DIR, "worker", "index.js")
        self.assertTrue(os.path.isfile(worker_js_path), f"未找到 worker/index.js: {worker_js_path}")
        js_script = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const workerUrl = pathToFileURL(process.env.WORKER_JS_PATH).href;
const mod = await import(workerUrl);
const worker = mod.default;

const slotId = process.env.TEST_SLOT_ID;
const cipherV1 = process.env.TEST_CIPHER_V1;
const cipherV2 = process.env.TEST_CIPHER_V2;

function createMockD1() {
  const table = new Map();
  return {
    table,
    prepare(sql) {
      const normalized = sql.replace(/\s+/g, " ").trim();
      return {
        bind(...args) {
          return {
            async first() {
              if (normalized.startsWith("SELECT") && normalized.includes("FROM sync_slots")) {
                const row = table.get(args[0]);
                return row ? { ...row } : null;
              }
              return null;
            },
            async run() {
              if (normalized.startsWith("INSERT INTO sync_slots")) {
                const [sid, b64, sz, upd] = args;
                if (table.has(sid)) {
                  throw new Error("UNIQUE constraint failed: sync_slots.slot_id");
                }
                table.set(sid, { slot_id: sid, version: 1, payload_b64: b64, size_bytes: sz, updated_at: upd });
                return { success: true, meta: { changes: 1 } };
              }
              if (normalized.startsWith("UPDATE sync_slots")) {
                const [b64, sz, upd, sid, expectedVer] = args;
                const cur = table.get(sid);
                if (!cur || cur.version !== expectedVer) {
                  return { success: true, meta: { changes: 0 } };
                }
                table.set(sid, { slot_id: sid, version: cur.version + 1, payload_b64: b64, size_bytes: sz, updated_at: upd });
                return { success: true, meta: { changes: 1 } };
              }
              return { success: true, meta: { changes: 0 } };
            },
          };
        },
      };
    },
  };
}

const db = createMockD1();
const env = { STATS_DB: db, GITHUB_REPO: "EjuneG/HoopCoach" };

// 1. OPTIONS CORS 必须允许 PUT
{
  const resp = await worker.fetch(new Request("https://worker.test/api/sync", { method: "OPTIONS" }), env, {});
  assert.equal(resp.status, 204);
  assert.ok((resp.headers.get("Access-Control-Allow-Methods") || "").includes("PUT"));
}

// 2. GET /health 保持兼容
{
  const resp = await worker.fetch(new Request("https://worker.test/health", { method: "GET" }), env, {});
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.sync_enabled, true);
}

// 3. 未绑定 STATS_DB 返回 503
{
  const rGet = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.1" },
    }),
    {},
    {}
  );
  assert.equal(rGet.status, 503);
  assert.equal((await rGet.json()).error, "sync_storage_unavailable");

  const rPut = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.1" },
      body: JSON.stringify({ slot_id: slotId, base_version: 0, payload_b64: cipherV1 }),
    }),
    {},
    {}
  );
  assert.equal(rPut.status, 503);
  assert.equal((await rPut.json()).error, "sync_storage_unavailable");
}

// 4. 非法 slot_id 返回 400
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync?slot=BAD_SLOT", {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.2" },
    }),
    env,
    {}
  );
  assert.equal(resp.status, 400);
}

// 5. 空槽 GET 返回 404
{
  const resp = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.2" },
    }),
    env,
    {}
  );
  assert.equal(resp.status, 404);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.exists, false);
  assert.equal(data.version, 0);
}

// 6. PUT base_version=0 首次建槽 -> 200 version=1
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 0, payload_b64: cipherV1 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.version, 1);
}

// 7. 并发重复 PUT base_version=0 -> 409 返回最新 version=1 与 payload_b64
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 0, payload_b64: cipherV2 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 409);
  const data = await resp.json();
  assert.equal(data.ok, false);
  assert.equal(data.error, "version_conflict");
  assert.equal(data.version, 1);
  assert.equal(data.payload_b64, cipherV1);
}

// 8. 正确 base_version=1 更新 -> 200 version=2
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 1, payload_b64: cipherV2 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.version, 2);
}

// 9. 过时 base_version=1 再次更新 -> 409 version=2
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 1, payload_b64: cipherV1 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 409);
  const data = await resp.json();
  assert.equal(data.version, 2);
  assert.equal(data.payload_b64, cipherV2);
}

// 10. GET 取回 version=2 密文供 Python 校验解密
let fetchedB64 = "";
{
  const resp = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.2" },
    }),
    env,
    {}
  );
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.exists, true);
  assert.equal(data.version, 2);
  fetchedB64 = data.payload_b64;
}

// 11. 超过 128 KB 返回 413
{
  const oversized = "A".repeat(128 * 1024 + 8);
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.3" },
      body: JSON.stringify({ slot_id: slotId, base_version: 2, payload_b64: oversized }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 413);
}

// 12. 独立 IP 限流（30 次内成功，第 31 次返回 429，另一 IP 不受影响）
{
  for (let i = 0; i < 30; i++) {
    const r = await worker.fetch(
      new Request(`https://worker.test/api/sync?slot=${slotId}`, {
        method: "GET",
        headers: { "CF-Connecting-IP": "10.0.0.99" },
      }),
      env,
      {}
    );
    assert.equal(r.status, 200, `req #${i + 1} should succeed`);
  }
  const limited = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.99" },
    }),
    env,
    {}
  );
  assert.equal(limited.status, 429);

  const otherIp = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.100" },
    }),
    env,
    {}
  );
  assert.equal(otherIp.status, 200);
}

console.log(JSON.stringify({ ok: true, fetched_b64: fetchedB64 }));
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js_script],
            env={
                **os.environ,
                "WORKER_JS_PATH": worker_js_path,
                "TEST_SLOT_ID": keys.slot_id,
                "TEST_CIPHER_V1": real_cipher_v1,
                "TEST_CIPHER_V2": real_cipher_v2,
            },
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node Worker ESM 测试失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(out["ok"])
        # 验证 Worker 存储并返回的密文可在 Python 侧完整认证解密
        decrypted = cs.decrypt_sync_payload(out["fetched_b64"], keys.enc_key, keys.mac_key)
        self.assertEqual(decrypted["note_pool"]["own_notes"]["42"]["score"], 688)


if __name__ == "__main__":
    unittest.main()
