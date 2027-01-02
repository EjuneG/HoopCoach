#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_crowd_dict.py — Knife 2 玩家共享匿名词典与暗改雷达 v1 客户端核心引擎全场景单测

严格覆盖：
1. HUD 配置 4 键默认/迁移与可重置匿名盐校验；
2. 精确整数区间交集反算引擎（单点/收敛/空交集 VARIANCE_WARNING / 暗改红警 STEALTH_CHANGE_ALERT）；
3. 四道防误报卫生门禁（1200 折半、属性/体力顶格、商店回体仅吃 eff66 不吃 PPA、日向返现、名雪/近江折扣、
   mates>0 与先斗/连抽/天赋隔离、已知随机项永不误报、未知实体过滤 100xxx）；
4. 隐私三重门禁（白名单、sanitize_text 零字节差异拒发、crowd_dict_enabled=False 零入队零 HTTP）；
5. Overlay 校验、单条坏项跳过、v2 未知顶层键前向兼容、硬锁「只补未知绝不覆写已知」与 ETag 304；
6. 远程熔断 `ingest_enabled=False` / 旧版拦截、队列 50 / 批 10 / 审计日志 20 环形上限、故障零崩溃与 rt1 AST 守卫。
"""

from __future__ import annotations

import ast
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import coach_catalogs as cc  # noqa: E402
import crowd_dict as cd  # noqa: E402
import issue_reporter  # noqa: E402
import storage_io  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None) -> None:
        self._buf = io.BytesIO(body)
        self.status = status
        self.code = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read() if n is None or n < 0 else self._buf.read(n)

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        return None


def _sign_overlay(obj: dict) -> dict:
    out = dict(obj)
    out.pop("sha256", None)
    out["sha256"] = cd.compute_overlay_sha256(out)
    return out


def _make_clean_state(**overrides) -> dict:
    base = {
        "chapter_cfg_id": 6,
        "round": 18,
        "ps": 60,
        "ps_max": 130,
        "props": {101: 500, 102: 520, 103: 480, 104: 510, 105: 490, 106: 505},
        "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
        "store_ppa": {2: 15, 3: 15, 4: 15, 5: 15},
        "store_extra_effect_pct": 0,
        "gasha_ppa": {1: 20, 2: 20, 3: 20, 4: 20},
        "main_char_id": 1001,
        "teammate_char_ids": [1004, 1007, 1012, 1013],
        "gasha_pool_stale": False,
    }
    base.update(overrides)
    return base


class TestCrowdDictConfigAndSalt(unittest.TestCase):
    def test_hud_config_defaults_and_salt_normalization(self) -> None:
        defaults = cc.get_default_hud_config()
        self.assertIs(defaults["crowd_dict_enabled"], False)
        self.assertIs(defaults["crowd_dict_prompted"], False)
        self.assertIs(defaults["crowd_dict_pull_enabled"], True)
        self.assertEqual(defaults["crowd_dict_install_salt"], "")

        valid_cfg = cc._normalize_hud_config_dict({
            "crowd_dict_enabled": True,
            "crowd_dict_prompted": True,
            "crowd_dict_pull_enabled": False,
            "crowd_dict_install_salt": "0123456789abcdef",
        })
        self.assertIs(valid_cfg["crowd_dict_enabled"], True)
        self.assertIs(valid_cfg["crowd_dict_prompted"], True)
        self.assertIs(valid_cfg["crowd_dict_pull_enabled"], False)
        self.assertEqual(valid_cfg["crowd_dict_install_salt"], "0123456789abcdef")

        for bad_salt in ("ABCDEF0123456789", "g" * 16, "a" * 33, "/home/alice", 12345, "abc def"):
            norm = cc._normalize_hud_config_dict({"crowd_dict_install_salt": bad_salt})
            self.assertEqual(norm["crowd_dict_install_salt"], "", f"非法盐未归空: {bad_salt!r}")

    def test_install_salt_lazy_generation_hash_and_reset(self) -> None:
        cfg = {"crowd_dict_enabled": True, "crowd_dict_install_salt": ""}
        s1 = cd.ensure_install_salt(cfg, persist=False)
        self.assertEqual(len(s1), 16)
        self.assertEqual(cfg["crowd_dict_install_salt"], s1)
        # 二次调用复用已有合法盐
        self.assertEqual(cd.ensure_install_salt(cfg, persist=False), s1)

        h1 = cd.compute_device_hash(s1)
        self.assertEqual(len(h1), 16)
        self.assertEqual(h1, cd.compute_device_hash(s1))

        s2 = cd.reset_install_salt(cfg, persist=False)
        self.assertEqual(len(s2), 16)
        self.assertNotEqual(s2, s1)
        self.assertEqual(cfg["crowd_dict_install_salt"], s2)
        self.assertNotEqual(cd.compute_device_hash(s2), h1)


class TestCrowdDictIntervalAndConsensus(unittest.TestCase):
    def test_invert_floor_mult_interval_exact_and_edge_cases(self) -> None:
        # base=20, store_ppa=15 + eff66=12 => mult=127/100 => floor(20*127/100)=25
        self.assertEqual(cd.invert_floor_mult_interval(25, 127, 100), (20, 20))
        # base=40, store_ppa=50 + eff66=12 => mult=162/100 => floor(40*162/100)=64
        self.assertEqual(cd.invert_floor_mult_interval(64, 162, 100), (40, 40))
        # base=3, mult=132/100 => obs=3 => exact (3, 3)
        self.assertEqual(cd.invert_floor_mult_interval(3, 132, 100), (3, 3))
        # 不可能解：mult=150/100 时 1->1, 2->3，不存在产出 obs=2 的正整数 base
        self.assertIsNone(cd.invert_floor_mult_interval(2, 150, 100))
        # 非正数与 bool 必须拒绝
        self.assertIsNone(cd.invert_floor_mult_interval(0, 100, 100))
        self.assertIsNone(cd.invert_floor_mult_interval(-5, 100, 100))
        self.assertIsNone(cd.invert_floor_mult_interval(10, 0, 100))
        self.assertIsNone(cd.invert_floor_mult_interval(True, 100, 100))  # type: ignore[arg-type]

        # 穷举验证：对 1..150 的所有真实 base 与常见倍率，反算区间必须包含原 base 且两端点回代精确等于 obs
        for mult in (100, 105, 112, 115, 127, 132, 150, 162, 185):
            for base in range(1, 151):
                obs = (base * mult) // 100
                iv = cd.invert_floor_mult_interval(obs, mult, 100)
                self.assertIsNotNone(iv)
                lo, hi = iv  # type: ignore[misc]
                self.assertLessEqual(lo, base)
                self.assertLessEqual(base, hi)
                self.assertEqual((lo * mult) // 100, obs)
                self.assertEqual((hi * mult) // 100, obs)

    def test_intersect_intervals_and_consensus_verdicts(self) -> None:
        self.assertEqual(cd.intersect_intervals([]), ("NO_DATA", None))
        # 窄区间收敛为唯一解
        self.assertEqual(cd.intersect_intervals([(19, 21), (20, 22), (18, 20)]), ("UNIQUE", (20, 20)))
        # 未完全收敛
        self.assertEqual(cd.intersect_intervals([(19, 22), (20, 23)]), ("NARROW_RANGE", (20, 22)))
        # 空交集绝不取均值
        self.assertEqual(cd.intersect_intervals([(10, 12), (15, 18)]), ("VARIANCE_WARNING", (15, 12)))

        # 1) HIGH_CONFIDENCE：独立设备>=3、独立IP>=2且交集唯一
        samples_ok = [
            {"device_hash": "d1", "ip_day_hash": "ip1", "clean_grade": "gold", "app_version": "0.32.1", "payload": {"base_lo": 20, "base_hi": 21}},
            {"device_hash": "d2", "ip_day_hash": "ip2", "clean_grade": "gold", "app_version": "0.32.1", "payload": {"base_lo": 19, "base_hi": 20}},
            {"device_hash": "d3", "ip_day_hash": "ip2", "clean_grade": "gold", "app_version": "0.32.1", "payload": {"base_lo": 20, "base_hi": 20}},
        ]
        res_ok = cd.evaluate_consensus(samples_ok)
        self.assertEqual(res_ok["verdict"], "HIGH_CONFIDENCE")
        self.assertEqual(res_ok["base_value"], 20)
        self.assertEqual(res_ok["distinct_devices"], 3)
        self.assertEqual(res_ok["distinct_ip_days"], 2)

        # 2) PENDING_MORE_SAMPLES：仅 2 台设备未达门槛
        res_pend = cd.evaluate_consensus(samples_ok[:2])
        self.assertEqual(res_pend["verdict"], "PENDING_MORE_SAMPLES")

        # 3) VARIANCE_WARNING：干净样本矛盾
        samples_var = [
            {"device_hash": "d1", "ip_day_hash": "ip1", "clean_grade": "gold", "payload": {"base_lo": 20, "base_hi": 20}},
            {"device_hash": "d2", "ip_day_hash": "ip2", "clean_grade": "gold", "payload": {"base_lo": 30, "base_hi": 30}},
            {"device_hash": "d3", "ip_day_hash": "ip3", "clean_grade": "gold", "payload": {"base_lo": 20, "base_hi": 20}},
        ]
        res_var = cd.evaluate_consensus(samples_var, local_expected_base=20)
        self.assertEqual(res_var["verdict"], "VARIANCE_WARNING")
        self.assertIsNone(res_var["base_value"])

        # 4) STEALTH_CHANGE_ALERT：最新版本 3 设备 2 IP 一致偏离静态值 20 -> 25
        samples_stealth = [
            {"device_hash": "d0", "ip_day_hash": "ip0", "clean_grade": "gold", "app_version": "0.31.0", "payload": {"base_lo": 20, "base_hi": 20}},
            {"device_hash": "d1", "ip_day_hash": "ip1", "clean_grade": "gold", "app_version": "0.32.1", "payload": {"base_lo": 25, "base_hi": 25}},
            {"device_hash": "d2", "ip_day_hash": "ip2", "clean_grade": "gold", "app_version": "0.32.1", "payload": {"base_lo": 25, "base_hi": 25}},
            {"device_hash": "d3", "ip_day_hash": "ip2", "clean_grade": "gold", "app_version": "0.32.1", "payload": {"base_lo": 25, "base_hi": 25}},
        ]
        res_alert = cd.evaluate_consensus(samples_stealth, local_expected_base=20, latest_app_version="0.32.1")
        self.assertEqual(res_alert["verdict"], "STEALTH_CHANGE_ALERT")
        self.assertEqual(res_alert["base_value"], 25)
        self.assertTrue(res_alert["local_mismatch"])

        # 若全是旧版样本，不得触发最新正式版 STEALTH_CHANGE_ALERT
        res_old_only = cd.evaluate_consensus(
            [
                {"device_hash": "d1", "ip_day_hash": "ip1", "clean_grade": "gold", "app_version": "0.31.0", "payload": {"base_lo": 25, "base_hi": 25}},
                {"device_hash": "d2", "ip_day_hash": "ip2", "clean_grade": "gold", "app_version": "0.31.0", "payload": {"base_lo": 25, "base_hi": 25}},
                {"device_hash": "d3", "ip_day_hash": "ip3", "clean_grade": "gold", "app_version": "0.31.0", "payload": {"base_lo": 25, "base_hi": 25}},
            ],
            local_expected_base=20,
            latest_app_version="0.32.1",
        )
        self.assertEqual(res_old_only["verdict"], "PENDING_MORE_SAMPLES")

        # 5) INFO_ONLY：仅 info_only 存在样本
        res_info = cd.evaluate_consensus([
            {"device_hash": "d1", "ip_day_hash": "ip1", "clean_grade": "info_only", "payload": {"item_id": 31299}},
        ])
        self.assertEqual(res_info["verdict"], "INFO_ONLY")


class TestCrowdDictHygieneGates(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_cd_gates_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        self._orig_audit = cd.UPLOAD_AUDIT_LOG_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.UPLOAD_AUDIT_LOG_PATH = os.path.join(self._tmp.name, "audit.jsonl")
        cd.reset_overlay_cache()
        self.obs = cd.CrowdDictObserver(audit_path=cd.UPLOAD_AUDIT_LOG_PATH)
        self.cfg_on = {
            "crowd_dict_enabled": True,
            "crowd_dict_pull_enabled": True,
            "crowd_dict_install_salt": "0123456789abcdef",
        }

    def tearDown(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.UPLOAD_AUDIT_LOG_PATH = self._orig_audit
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_1200_halving_and_cap_truncation_blocked(self) -> None:
        # 1) 过 1200 折半：已知 31019 投射秘籍(base=20, ppa=15 => 23, 过1200折半得+11)绝不误报 conflict_local=1
        st = _make_clean_state()
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31019,
            "atomic_clean": True,
            "price_paid": 60,
            "props_before": {101: 1210},
            "props_after": {101: 1221},
            "prop_max_after": {101: 1600},
            "store_ppa": {2: 15},
            "eff66_s2": 0,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 未知商品过 1200 折半 -> 降级 info_only 且不产出 base_lo/base_hi
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31991,
            "atomic_clean": True,
            "price_paid": 60,
            "props_before": {101: 1190},
            "props_after": {101: 1206},
            "prop_max_after": {101: 1600},
            "store_ppa": {2: 15, 3: 15, 4: 15, 5: 15},
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        item = self.obs.peek_queue()[-1]
        self.assertEqual(item["clean_grade"], "info_only")
        self.assertIs(item["payload"]["clean_stat"], False)
        self.assertNotIn("base_lo", item["payload"])

        # 2) 未到 1200 但属性触顶截断 (1095 -> 1100 == cap 1100) -> 已知项 0 误报，未知项 clean_stat=False
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31019,
            "atomic_clean": True,
            "props_before": {101: 1095},
            "props_after": {101: 1100},
            "prop_max_after": {101: 1100},
            "store_ppa": {2: 15},
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 3) 体力顶格截断 (120 -> 130 == ps_cap 130) & 体力归零截断 (10 -> 0) -> 已知项 0 误报，未知项 clean_ps=False
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31000,
            "atomic_clean": True,
            "ps_before": 120,
            "ps_after": 130,
            "ps_cap_after": 130,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31992,
            "atomic_clean": True,
            "ps_before": 120,
            "ps_after": 130,
            "ps_cap_after": 130,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        ps_item = self.obs.peek_queue()[-1]
        self.assertEqual(ps_item["clean_grade"], "info_only")
        self.assertIs(ps_item["payload"]["clean_ps"], False)
        self.assertNotIn("inferred_ps_lo", ps_item["payload"])

        # 体力归零截断 (ps_after == 0) 同样判 clean_ps=False
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31996,
            "atomic_clean": True,
            "ps_before": 15,
            "ps_after": 0,
            "ps_cap_after": 130,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        ps_zero_item = self.obs.peek_queue()[-1]
        self.assertEqual(ps_zero_item["clean_grade"], "info_only")
        self.assertIs(ps_zero_item["payload"]["clean_ps"], False)

    def test_store_potion_only_eats_eff66_not_store_ppa(self) -> None:
        st = _make_clean_state(store_ppa={2: 50, 3: 50, 4: 50, 5: 50}, store_extra_effect_pct=12)
        # 已知 31000 (ps=20) 在 store_ppa=50%, eff66_s2=12% 时实测 +22 (floor(20*1.12)) -> 精确匹配静默不报
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31000,
            "atomic_clean": True,
            "ps_before": 40,
            "ps_after": 62,
            "ps_cap_after": 130,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 未知回体药 31993 (真实 base=50) 在 store_ppa=50%, eff66_s2=12% 实测 +56 -> 按 112/100 精准反算 (50, 50)
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31993,
            "atomic_clean": True,
            "price_paid": 80,
            "ps_before": 30,
            "ps_after": 86,
            "ps_cap_after": 130,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        it = self.obs.peek_queue()[-1]
        self.assertEqual(it["clean_grade"], "gold")
        self.assertEqual(it["payload"]["mult_num"], 112)
        self.assertEqual(it["payload"]["eff66_s2"], 12)
        self.assertEqual(it["payload"]["inferred_ps_lo"], 50)
        self.assertEqual(it["payload"]["inferred_ps_hi"], 50)
        self.assertEqual(it["payload"]["base_lo"], 50)
        self.assertEqual(it["payload"]["base_hi"], 50)
        self.assertNotIn("ppa_pct", it["payload"])

    def test_store_stealth_conflict_detection_vs_clean_match(self) -> None:
        st = _make_clean_state(store_ppa={2: 15}, store_extra_effect_pct=12)
        # 31019 投射秘籍 base=20，mult=127/100 => floor(20*127/100)=25 -> 匹配时静默丢弃
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31019,
            "atomic_clean": True,
            "props_before": {101: 400},
            "props_after": {101: 425},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 若官方暗改 31019 为 base=15 => 分开 floor: 15 + floor(15*15/100) + floor(15*12/100) = 15+2+1 = 18 -> 触发 conflict_local=1 且反算 [15, 15]
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 31019,
            "atomic_clean": True,
            "props_before": {101: 400},
            "props_after": {101: 418},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        cf = self.obs.peek_queue()[-1]
        self.assertEqual(cf["obs_kind"], "store_diff")
        self.assertEqual(cf["clean_grade"], "gold")
        self.assertEqual(cf["conflict_local"], 1)
        self.assertEqual(cf["payload"]["local_expected"], 20)
        self.assertEqual(cf["payload"]["base_lo"], 15)
        self.assertEqual(cf["payload"]["base_hi"], 15)

        # 若阵容含商店倍率天赋角色 (1038 降旗)，即使数值变成 37 也绝不误报 conflict_local=1
        st_talent = _make_clean_state(teammate_char_ids=[1038, 1007, 1012, 1013], store_ppa={2: 15}, store_extra_effect_pct=12)
        cd.append_crowd_event(st_talent, {
            "type": "store_buy_diff",
            "item_id": 31019,
            "atomic_clean": True,
            "props_before": {101: 400},
            "props_after": {101: 437},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_talent, hud_config=self.cfg_on), 0)

    def test_hinata_cashback_nayuki_discount_and_probabilistic_items(self) -> None:
        # 1) 日向巡 1047 返现 + 名雪 1019 减价
        st_hn = _make_clean_state(teammate_char_ids=[1047, 1019, 1007, 1012])
        cd.append_crowd_event(st_hn, {
            "type": "store_buy_diff",
            "item_id": 31994,
            "atomic_clean": True,
            "price_paid": 45,
            "gold_delta": -15,  # 扣 45 但第 3 件返 +30
            "props_before": {102: 500},
            "props_after": {102: 523},
            "prop_max_after": {102: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_hn, hud_config=self.cfg_on), 1)
        it = self.obs.peek_queue()[-1]
        self.assertIs(it["payload"]["has_cashback"], True)
        self.assertIs(it["payload"]["price_clean"], False)
        self.assertNotIn("gold_delta", it["payload"])
        self.assertNotIn("price", it["payload"])
        self.assertEqual(it["payload"]["price_paid"], 45)
        # 属性本身不受日向/名雪影响，依然精确反算 base=20
        self.assertEqual(it["payload"]["base_lo"], 20)
        self.assertEqual(it["payload"]["base_hi"], 20)

        # 2) 已知随机项 (31047/1121 大乐透, 31017 偶然饮料++, 31206 盲盒三明治, 31059 怪味饮料, 31109 奇妙秘籍+) 绝不触发 conflict_local=1
        st_clean = _make_clean_state()
        for iid in (31047, 31017, 31206, 31059, 31109):
            self.assertTrue(cd.is_known_probabilistic_store_item(iid, cc.BLIZZARD_STORE_ITEM_CATALOG.get(iid)))
            cd.append_crowd_event(st_clean, {
                "type": "store_buy_diff",
                "item_id": iid,
                "atomic_clean": True,
                "props_before": {101: 400},
                "props_after": {101: 499},
                "prop_max_after": {101: 1600},
                "ps_before": 40,
                "ps_after": 40,
                "ps_cap_after": 130,
            })
        self.assertEqual(self.obs.drain_state_events(st_clean, hud_config=self.cfg_on), 0)

        # 未知理疗 400105 属于 KNOWN_PROBABILISTIC_STORE_IDS -> 标 known_probabilistic=True、info_only、conflict_local=0
        cd.append_crowd_event(st_clean, {
            "type": "store_buy_diff",
            "item_id": 400105,
            "atomic_clean": True,
            "props_before": {101: 400},
            "props_after": {101: 418},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_clean, hud_config=self.cfg_on), 1)
        it_p = self.obs.peek_queue()[-1]
        self.assertEqual(it_p["conflict_local"], 0)
        self.assertEqual(it_p["clean_grade"], "info_only")
        self.assertIs(it_p["payload"]["known_probabilistic"], True)
        self.assertNotIn("base_lo", it_p["payload"])

        # 3) 非原子单步 (atomic_clean=False) 未知项降级 unknown_id (info_only)，绝不产 store_diff
        cd.append_crowd_event(st_clean, {
            "type": "store_buy_diff",
            "item_id": 31995,
            "atomic_clean": False,
            "props_before": {101: 400},
            "props_after": {101: 450},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_clean, hud_config=self.cfg_on), 1)
        it_na = self.obs.peek_queue()[-1]
        self.assertEqual(it_na["obs_kind"], "unknown_id")
        self.assertEqual(it_na["clean_grade"], "info_only")

    def test_gasha_gates_mates_ponto_stale_oumi_ocr_and_unknown_entity(self) -> None:
        # 1) mates > 0 / 先斗 1032 / gasha_pool_stale 隔离：已知扭蛋 30004 (蓝投射+30) 0 误报，未知 30055 降级 unknown_id
        st_ponto = _make_clean_state(teammate_char_ids=[1032, 1007, 1012, 1013])
        cd.append_crowd_event(st_ponto, {
            "type": "gasha_buy_diff",
            "cfg_id": 30004,
            "atomic_clean": True,
            "mates": 0,
            "props_before": {101: 400},
            "props_after": {101: 470},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_ponto, hud_config=self.cfg_on), 0)

        st_clean = _make_clean_state()
        cd.append_crowd_event(st_clean, {
            "type": "gasha_buy_diff",
            "cfg_id": 35502,
            "atomic_clean": True,
            "mates": 2,
            "price": 80,
            "props_before": {101: 400},
            "props_after": {101: 460},
            "prop_max_after": {101: 1600},
            "ps_max_confirmed": True,
            "ps_cap_before": 130,
            "ps_cap_after": 110,
        })
        self.assertEqual(self.obs.drain_state_events(st_clean, hud_config=self.cfg_on), 1)
        g_sv = self.obs.peek_queue()[-1]
        self.assertEqual(g_sv["obs_kind"], "gasha_diff")
        self.assertEqual(g_sv["clean_grade"], "silver")
        self.assertEqual(g_sv["payload"]["mates"], 2)
        self.assertEqual(g_sv["payload"]["max_ps_delta"], -20)
        self.assertIs(g_sv["payload"]["clean_stat"], False)
        self.assertIs(g_sv["payload"]["clean_ps"], False)
        self.assertNotIn("base_lo", g_sv["payload"])
        self.assertNotIn("inferred_mode", g_sv["payload"])

        # 2) 纯净雪原扭蛋差分（mates=0, 无先斗/天赋, gasha_ppa[2]=25, eff66_s2=12 不参与扭蛋）
        # 先验证连抽过期池 gasha_pool_stale=True 时：已知扭蛋 0 误报，未知扭蛋降级 unknown_id (info_only)
        st_stale = _make_clean_state(gasha_pool_stale=True)
        cd.append_crowd_event(st_stale, {
            "type": "gasha_buy_diff",
            "cfg_id": 30004,
            "atomic_clean": True,
            "mates": 0,
            "props_before": {101: 400},
            "props_after": {101: 490},
            "prop_max_after": {101: 1600},
        })
        cd.append_crowd_event(st_stale, {
            "type": "gasha_buy_diff",
            "cfg_id": 35501,
            "atomic_clean": True,
            "mates": 0,
            "props_before": {101: 400},
            "props_after": {101: 450},
            "prop_max_after": {101: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_stale, hud_config=self.cfg_on), 1)
        stale_it = self.obs.peek_queue()[-1]
        self.assertEqual(stale_it["obs_key"], "gasha:blizzard:35501")
        self.assertEqual(stale_it["obs_kind"], "unknown_id")
        self.assertEqual(stale_it["clean_grade"], "info_only")

        st_gclean = _make_clean_state(gasha_ppa={1: 10, 2: 25, 3: 30, 4: 40}, store_extra_effect_pct=12)
        cd.append_crowd_event(st_gclean, {
            "type": "gasha_buy_diff",
            "cfg_id": 30055,
            "atomic_clean": True,
            "mates": 0,
            "price": 80,
            "props_before": {103: 400},
            "props_after": {103: 460},  # +60 = floor(48 * 125 / 100)
            "prop_max_after": {103: 1600},
        })
        self.assertEqual(self.obs.drain_state_events(st_gclean, hud_config=self.cfg_on), 1)
        g_gold = self.obs.peek_queue()[-1]
        self.assertEqual(g_gold["obs_kind"], "gasha_diff")
        self.assertEqual(g_gold["clean_grade"], "gold")
        self.assertEqual(g_gold["payload"]["mult_num"], 125)
        self.assertEqual(g_gold["payload"]["base_lo"], 48)
        self.assertEqual(g_gold["payload"]["base_hi"], 48)

        # 3) 近江 1003 扭蛋减价 -> gasha_pool 标 price_clean=False，传 price_paid
        st_oumi = _make_clean_state(teammate_char_ids=[1003, 1007, 1012, 1013])
        cd.append_crowd_event(st_oumi, {
            "type": "gasha_pool",
            "items": [
                {"cfg_id": 30001, "price": 50, "mates": 0},  # 已知跳过
                {"cfg_id": 30060, "price": 85, "mates": 1, "trans_id_list": [30060]},  # 未知上报
            ],
        })
        self.assertEqual(self.obs.drain_state_events(st_oumi, hud_config=self.cfg_on), 1)
        gp = self.obs.peek_queue()[-1]
        self.assertEqual(gp["obs_key"], "gasha:blizzard:30060")
        self.assertIs(gp["payload"]["price_clean"], False)
        self.assertEqual(gp["payload"]["price_paid"], 85)
        self.assertNotIn("price", gp["payload"])

        # 4) gasha_ocr 置信度与 base_cfg_id 门禁
        cd.append_crowd_event(st_clean, {
            "type": "gasha_ocr",
            "cfg_id": 30055,
            "base_cfg_id": 95,
            "upgrade_tier": 0,
            "confidence": 0.72,  # 低于 0.85 拒绝
            "title": "小游戏强化",
        })
        cd.append_crowd_event(st_clean, {
            "type": "gasha_ocr",
            "cfg_id": 30055,
            "base_cfg_id": 999999,  # 非法 base_cfg_id 拒绝
            "upgrade_tier": 0,
            "confidence": 0.95,
        })
        cd.append_crowd_event(st_clean, {
            "type": "gasha_ocr",
            "cfg_id": 30055,
            "base_cfg_id": 95,
            "upgrade_tier": 1,
            "confidence": 0.93,
            "tier_color": "purple",
            "title": "小游戏强化",
            "reason": "exact_title",
            "screenshot_path": "/home/alice/secret.png",  # 非白名单键必须被忽略
        })
        self.assertEqual(self.obs.drain_state_events(st_clean, hud_config=self.cfg_on), 1)
        ocr_it = self.obs.peek_queue()[-1]
        self.assertEqual(ocr_it["obs_kind"], "gasha_ocr")
        self.assertEqual(ocr_it["payload"]["base_cfg_id"], 95)
        self.assertEqual(ocr_it["payload"]["upgrade_tier"], 1)
        self.assertNotIn("screenshot_path", ocr_it["payload"])

        # 5) unknown_entity 跳过 100xxx 球星卡动态剧情，保留其他未知 event / state / equip
        cd.append_crowd_event(st_clean, {"type": "unknown_entity", "entity_kind": "event", "entity_id": 100523})
        cd.append_crowd_event(st_clean, {"type": "unknown_entity", "entity_kind": "event", "entity_id": 500123, "source_type": 13})
        cd.append_crowd_event(st_clean, {"type": "unknown_entity", "entity_kind": "state", "entity_id": 600099})
        cd.append_crowd_event(st_clean, {"type": "unknown_entity", "entity_kind": "equip", "entity_id": 11099})
        self.assertEqual(self.obs.drain_state_events(st_clean, hud_config=self.cfg_on), 2)
        keys = [x["obs_key"] for x in self.obs.peek_queue()[-2:]]
        self.assertEqual(keys, ["unknown:state:600099", "unknown:equip:11099"])


class TestCrowdDictPrivacyKillSwitchAndAudit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_cd_priv_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        self._orig_audit = cd.UPLOAD_AUDIT_LOG_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.UPLOAD_AUDIT_LOG_PATH = os.path.join(self._tmp.name, "audit.jsonl")
        cd.reset_overlay_cache()
        self.obs = cd.CrowdDictObserver(
            audit_path=cd.UPLOAD_AUDIT_LOG_PATH,
            base_url="https://mock.worker.example",
        )
        self.cfg_on = {
            "crowd_dict_enabled": True,
            "crowd_dict_pull_enabled": True,
            "crowd_dict_install_salt": "abcdef0123456789",
        }
        self.cfg_off = {
            "crowd_dict_enabled": False,
            "crowd_dict_pull_enabled": True,
            "crowd_dict_install_salt": "",
        }

    def tearDown(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.UPLOAD_AUDIT_LOG_PATH = self._orig_audit
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_disabled_hard_zero_enqueue_and_zero_http(self) -> None:
        st = _make_clean_state()
        cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 31299, "price": 70})
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_off), 0)
        self.assertEqual(self.obs.pending_count(), 0)
        # 事件缓冲区已清空，防止后续开启后追溯上报
        self.assertEqual(st.get("_crowd_events"), [])

        called = []

        def _fake_opener(req, timeout=5.0):
            called.append(req.full_url)
            return _FakeHTTPResponse(b'{"ok":true}')

        res = self.obs.flush_sync(opener=_fake_opener, hud_config=self.cfg_off)
        self.assertTrue(res["skipped"])
        self.assertEqual(called, [])

    def test_privacy_sanitize_byte_diff_rejects_sensitive_payloads(self) -> None:
        st = _make_clean_state()
        sensitive_strings = [
            r"C:\Users\alice\Documents\LQSN",
            r"C:\\Users\\alice\\log.txt",
            "/home/bob/Workspace/secret",
            "/Users/bob/Desktop/a.txt",
            "uid ob_1234567890",
            "player 1001234567",
            "openid wx_abc123_def",
            "Authorization: Basic dXNlcjpwYXNz",
            "Bearer abcdef12",
            "tok ghp_1234567890abcdef1234",
            "pat github_pat_1234567890abcdef12345678",
            "key sk-abcdef12345678901234",
        ]
        for idx, leak in enumerate(sensitive_strings):
            cd.append_crowd_event(st, {
                "type": "gasha_ocr",
                "cfg_id": 35000 + idx,
                "base_cfg_id": 95,
                "upgrade_tier": 0,
                "confidence": 0.95,
                "title": leak,
            })
        added = self.obs.drain_state_events(st, hud_config=self.cfg_on)
        self.assertEqual(added, 0)
        self.assertEqual(self.obs.pending_count(), 0)
        self.assertEqual(self.obs.stats["privacy_blocked"], len(sensitive_strings))

        # 额外验证：即便发送队列在 flush 前被外部注入敏感路径或嵌套类型混淆，flush_sync 也会拒发且不触发 HTTP
        called = []
        self.obs._queue.append({
            "obs_key": "gasha:blizzard:35099",
            "obs_kind": "gasha_ocr",
            "chapter_family": "blizzard",
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": {"cfg_id": 35099, "title": r"C:\\Users\\bob\\secret"},
        })
        res_blk = self.obs.flush_sync(
            opener=lambda req, timeout=5.0: called.append(req) or _FakeHTTPResponse(b'{"ok":true}'),
            hud_config=self.cfg_on,
        )
        self.assertFalse(res_blk["ok"])
        self.assertEqual(res_blk["reason"], "privacy_sanitize_diff")
        self.assertEqual(called, [])

    def test_observe_payload_strict_field_types_block_nested_confusion(self) -> None:
        # 1) 嵌套对象伪装标量（如 item_id: {role_id, openid}）必须在入队与发送双关被拦截
        bad_nested = {
            "obs_key": "store:blizzard:31299",
            "obs_kind": "store_diff",
            "chapter_family": "blizzard",
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": {"item_id": {"role_id": "1001234567", "openid": "wx_abc"}},
        }
        self.assertFalse(self.obs._enqueue_observation(bad_nested))
        self.assertEqual(self.obs.pending_count(), 0)

        # 2) 其他典型字段类型/枚举越界全部拦截
        bad_payloads = [
            {"item_id": True},  # bool 伪装 int
            {"price_clean": "true"},  # str 伪装 bool
            {"stat_deltas": {"999": 10}},  # 非 101..106 键
            {"stat_deltas": {"101": 5000}},  # 超 -2000..2000 范围
            {"states_added": ["not_int"]},  # 非 int 列表元素
            {"local_expected": {"nested": 1}},  # dict 伪装标量
            {"local_expected": "uid 1001234567"},  # 含裸 10 位 UID
            {"confidence": 1.5},  # 超 0..1 范围
            {"inferred_mode": "other"},  # 禁止的 mode 枚举
            {"tier_color": "unknown"},  # 禁止的 tier_color 枚举
            {"entity_kind": "player"},  # 非 event|state|equip
        ]
        for idx, bp in enumerate(bad_payloads):
            ok = self.obs._enqueue_observation({
                "obs_key": f"store:blizzard:{36000 + idx}",
                "obs_kind": "store_diff",
                "chapter_family": "blizzard",
                "clean_grade": "gold",
                "conflict_local": 0,
                "payload": bp,
            })
            self.assertFalse(ok, f"非法 payload 未被拦截: {bp!r}")
        self.assertEqual(self.obs.pending_count(), 0)

        # 3) 合法强类型（含 all_5、white、local_expected 数值与安全字符串）正常通过
        good_item = {
            "obs_key": "store:blizzard:36999",
            "obs_kind": "store_diff",
            "chapter_family": "blizzard",
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": {
                "item_id": 36999,
                "price_clean": True,
                "stat_deltas": {"101": 20, "102": 20},
                "states_added": [301, 302],
                "inferred_mode": "all_5",
                "tier_color": "white",
                "confidence": 0.92,
                "local_expected": 20,
            },
        }
        self.assertTrue(self.obs._enqueue_observation(good_item))
        self.assertEqual(self.obs.pending_count(), 1)

        # 4) device_hash 含 10 位连续数字时绝不被误杀（裸 UID 正则仅作用于 payload 字符串值）
        sent_hashes: list[str] = []
        with mock.patch.object(cd, "compute_device_hash", return_value="1234567890abcdef"):
            r_ok = self.obs.flush_sync(
                opener=lambda req, timeout=5.0: (
                    sent_hashes.append(json.loads(req.data.decode("utf-8"))["device_hash"])
                    or _FakeHTTPResponse(b'{"ok":true,"accepted":1,"deduplicated":0,"ingest_enabled":true}')
                ),
                hud_config=self.cfg_on,
            )
        self.assertTrue(r_ok["ok"])
        self.assertEqual(sent_hashes, ["1234567890abcdef"])

    def test_empty_salt_copy_stable_device_hash_and_clear_pending_queue(self) -> None:
        # 1) 连续多次传入空盐浅拷贝 dict({"crowd_dict_enabled": True, "crowd_dict_install_salt": ""})
        #    必须产出完全一致的稳定 device_hash（绝不每批随机换新设备号）
        st = _make_clean_state()
        base_empty_cfg = {"crowd_dict_enabled": True, "crowd_dict_install_salt": ""}
        seen_hashes: list[str] = []

        def _cap_opener(req, timeout=5.0):
            body = json.loads(req.data.decode("utf-8"))
            seen_hashes.append(body["device_hash"])
            return _FakeHTTPResponse(b'{"ok":true,"accepted":1,"deduplicated":0,"ingest_enabled":true}')

        with mock.patch.object(cc, "load_hud_config", return_value={"crowd_dict_enabled": True, "crowd_dict_install_salt": ""}):
            for i in range(3):
                cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 37000 + i, "price": 60})
                self.assertEqual(self.obs.drain_state_events(st, hud_config=dict(base_empty_cfg)), 1)
                r = self.obs.flush_sync(opener=_cap_opener, hud_config=dict(base_empty_cfg))
                self.assertTrue(r["ok"])
                self.assertEqual(r["sent"], 1)

        self.assertEqual(len(seen_hashes), 3)
        self.assertEqual(len(set(seen_hashes)), 1, f"空盐副本多次 flush 换了 device_hash: {seen_hashes}")

        # 2) crowd_dict_enabled=False 时绝不生成兜底盐
        obs_off = cd.CrowdDictObserver(audit_path=cd.UPLOAD_AUDIT_LOG_PATH, base_url="https://mock.worker.example")
        r_off = obs_off.flush_sync(opener=_cap_opener, hud_config={"crowd_dict_enabled": False, "crowd_dict_install_salt": ""})
        self.assertTrue(r_off["skipped"])
        self.assertEqual(obs_off._fallback_salt, "")

        # 3) clear_pending_queue 立即清空内存队列并返回清除条数，随后 flush 零请求
        for i in range(4):
            cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 37100 + i, "price": 60})
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 4)
        self.assertEqual(self.obs.pending_count(), 4)
        cleared = self.obs.clear_pending_queue()
        self.assertEqual(cleared, 4)
        self.assertEqual(self.obs.pending_count(), 0)
        calls_after = []
        r_empty = self.obs.flush_sync(
            opener=lambda req, timeout=5.0: calls_after.append(req) or _FakeHTTPResponse(b'{"ok":true}'),
            hud_config=self.cfg_on,
        )
        self.assertTrue(r_empty["skipped"])
        self.assertEqual(calls_after, [])

        # 4) reset_install_salt 同步刷新全局单例 observer 的兜底盐
        g_obs = cd.get_observer()
        g_obs.reset()
        g_obs.set_fallback_salt("0011223344556677")
        new_s = cd.reset_install_salt({"crowd_dict_install_salt": "0011223344556677"}, persist=False)
        self.assertEqual(g_obs._fallback_salt, new_s)
        self.assertNotEqual(new_s, "0011223344556677")
        g_obs.reset()

    def test_remote_kill_switch_pauses_ingest(self) -> None:
        st = _make_clean_state()
        cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 31299, "price": 70})
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)

        calls = []

        def _kill_opener(req, timeout=5.0):
            calls.append(req)
            body = json.dumps({"ok": True, "accepted": 0, "deduplicated": 0, "ingest_enabled": False, "dict_version": "1"}).encode("utf-8")
            return _FakeHTTPResponse(body, status=200)

        res1 = self.obs.flush_sync(opener=_kill_opener, hud_config=self.cfg_on)
        self.assertTrue(res1["paused"])
        self.assertTrue(self.obs.is_ingest_paused())
        self.assertEqual(len(calls), 1)

        # 熔断后不再入队、不再发请求
        cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 31300, "price": 80})
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)
        res2 = self.obs.flush_sync(opener=_kill_opener, hud_config=self.cfg_on)
        self.assertTrue(res2["skipped"])
        self.assertEqual(len(calls), 1)

        # client_version_too_old 同样自动暂停上报
        self.obs.reset()
        cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 31301, "price": 80})
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        res_old = self.obs.flush_sync(
            opener=lambda req, timeout=5.0: _FakeHTTPResponse(
                json.dumps({
                    "ok": True,
                    "accepted": 0,
                    "deduplicated": 0,
                    "ingest_enabled": True,
                    "min_client_version": "0.99.0",
                    "dict_version": "2",
                    "reason": "client_version_too_old",
                }).encode("utf-8")
            ),
            hud_config=self.cfg_on,
        )
        self.assertTrue(res_old["paused"])
        self.assertTrue(self.obs.is_ingest_paused())

        # 拉取到 ingest_enabled=False 的 overlay 同样熔断全局单例 observer
        global_obs = cd.get_observer()
        global_obs.reset()
        ov_off = _sign_overlay(cd.build_empty_overlay(dict_version="kill.1", ingest_enabled=False))
        r_ov_off = cd.refresh_overlay_sync(
            force=True,
            opener=lambda req, timeout=5.0: _FakeHTTPResponse(json.dumps(ov_off).encode("utf-8")),
            base_url="https://mock.worker.example",
            cache_path=cd.OVERLAY_CACHE_PATH,
        )
        self.assertTrue(r_ov_off["ok"])
        self.assertTrue(global_obs.is_ingest_paused())
        global_obs.reset()

    def test_queue_cap_50_batch_10_wire_schema_and_audit_ring_20(self) -> None:
        st = _make_clean_state()
        # 写入 65 个不同未知商品（分批 drain 避免 16 条 state 环形截断）
        for i in range(65):
            cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 32000 + i, "price": 50})
            if (i + 1) % 10 == 0 or i == 64:
                self.obs.drain_state_events(st, hud_config=self.cfg_on)
        # 队列硬上限 50（最旧 15 条被淘汰）
        self.assertEqual(self.obs.pending_count(), 50)

        sent_bodies: list[dict] = []

        def _ok_opener(req, timeout=5.0):
            self.assertLessEqual(timeout, 5.0)
            raw = json.loads(req.data.decode("utf-8"))
            self.assertEqual(set(raw.keys()), cd.OBSERVE_TOP_ALLOWED_KEYS)
            self.assertEqual(raw["schema"], 1)
            self.assertLessEqual(len(raw["items"]), 10)
            for it in raw["items"]:
                self.assertEqual(set(it.keys()), cd.OBSERVE_ITEM_ALLOWED_KEYS)
                self.assertTrue(set(it["payload"].keys()).issubset(cd.OBSERVE_PAYLOAD_ALLOWED_KEYS))
            sent_bodies.append(raw)
            return _FakeHTTPResponse(
                json.dumps({"ok": True, "accepted": len(raw["items"]), "deduplicated": 0, "ingest_enabled": True, "dict_version": "0"}).encode("utf-8")
            )

        # 冲刷 3 批 = 30 条 -> 审计日志环形上限严格保留最近 20 条
        for _ in range(3):
            r = self.obs.flush_sync(opener=_ok_opener, hud_config=self.cfg_on)
            self.assertTrue(r["ok"])
            self.assertEqual(r["sent"], 10)

        self.assertEqual(len(sent_bodies), 3)
        audit = cd.read_upload_audit_log(limit=50, audit_path=cd.UPLOAD_AUDIT_LOG_PATH)
        self.assertEqual(len(audit), 20)
        # 校验最后一条对应最后发出的一批末尾
        self.assertEqual(audit[-1]["obs_key"], sent_bodies[-1]["items"][-1]["obs_key"])

    def test_sample_payload_preview_valid_and_clean(self) -> None:
        preview = cd.get_sample_payload_preview()
        self.assertEqual(issue_reporter.sanitize_text(preview), preview)
        parsed = json.loads(preview)
        self.assertEqual(set(parsed.keys()), cd.OBSERVE_TOP_ALLOWED_KEYS)
        self.assertEqual(parsed["schema"], 1)
        self.assertEqual(len(parsed["items"]), 1)
        it = parsed["items"][0]
        self.assertEqual(set(it.keys()), cd.OBSERVE_ITEM_ALLOWED_KEYS)
        self.assertTrue(set(it["payload"].keys()).issubset(cd.OBSERVE_PAYLOAD_ALLOWED_KEYS))


class TestCrowdDictOverlayAndHardLock(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_cd_ov_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "community_dict_overlay.json")
        cd.reset_overlay_cache()

    def tearDown(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_overlay_validation_partial_skip_v2_forward_compat_and_hard_lock(self) -> None:
        raw_ov = _sign_overlay({
            "schema": 1,
            "dict_version": "2026-12-28.1",
            "ingest_enabled": True,
            "min_client_version": "0.32.0",
            "published_at": "2026-12-28T10:00:00Z",
            "notes": "v1 smoke",
            # v2 顶层预留字段：必须静默忽略且不影响 SHA-256 校验
            "events": {"999001": {"name": "future"}},
            "overrides": {"enabled": False},
            "store_items": {
                "blizzard": {
                    # 试图覆写已知静态项 31000（数值在合法范围内得以进入 overlay，用于真实检验 lookup 硬锁拒绝）
                    "31000": {"name": "伪造精力饮料", "cat": "stamina", "orig_price": 30, "ps": 150},
                    # 合法未知项
                    "31299": {"name": "雪原热可可", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 101, "gain": 25, "ppa_bucket": 2, "uses_store_ppa": True},
                    # 合法 all_5 模式 & max_ps < ps（如回体+20/上限+10）& 省略 name 默认 ""
                    "31296": {"cat": "stat", "orig_price": 100, "mode": "all_5", "per_stat": 10, "gain": 50, "ppa_bucket": 2, "ps": 20, "max_ps": 10},
                    # 单条非法项：超范围 / 未知键 / 禁止的 mode="other" / 缺必填 orig_price
                    "31298": {"name": "坏条目", "cat": "stat", "orig_price": 60, "gain": 99999},
                    "31297": {"name": "非法键", "cat": "stat", "orig_price": 60, "evil_key": 1},
                    "31295": {"name": "非法模式other", "cat": "stat", "orig_price": 60, "mode": "other"},
                    "31294": {"name": "缺原价", "cat": "stat", "gain": 20},
                },
                "ch5": {
                    "1001": {"name": "伪造老精力饮料", "cat": "stamina", "orig_price": 30, "ps": 150},
                    "99901": {"name": "老剧本未知药", "cat": "stamina", "orig_price": 50, "ps": 35},
                },
            },
            "blizzard_gashapon": {
                # 试图覆写已知静态扭蛋 30001 与 1阶 30071
                "30001": {"base_cfg_id": 82, "upgrade_tier": 0, "name": "伪造覆盖"},
                "30071": {"base_cfg_id": 82, "upgrade_tier": 1, "name": "伪造覆盖1阶"},
                # 合法未知扭蛋 30055 与 white 颜色
                "30055": {"base_cfg_id": 95, "upgrade_tier": 0, "name": "小游戏强化", "tier_color": "purple"},
                "30060": {"base_cfg_id": 96, "upgrade_tier": 1, "name": "白卡测试", "tier_color": "white"},
                # 非法 base_cfg_id / 越界 key / 非法 tier_color="unknown" 仅跳过单条
                "30990": {"base_cfg_id": 999999, "upgrade_tier": 0},
                "29999": {"base_cfg_id": 95, "upgrade_tier": 0},
                "30991": {"base_cfg_id": 95, "upgrade_tier": 0, "tier_color": "unknown"},
            },
        })

        sanitized, stats = cd.validate_and_sanitize_overlay(raw_ov)
        self.assertIsNotNone(sanitized)
        self.assertTrue(stats["ok"])
        self.assertEqual(stats["skipped_items"], 7)
        self.assertNotIn("events", sanitized)  # type: ignore[operator]
        self.assertNotIn("overrides", sanitized)  # type: ignore[operator]
        self.assertIn("31000", sanitized["store_items"]["blizzard"])  # type: ignore[index]
        self.assertIn("1001", sanitized["store_items"]["ch5"])  # type: ignore[index]
        self.assertIn("31299", sanitized["store_items"]["blizzard"])  # type: ignore[index]
        self.assertIn("31296", sanitized["store_items"]["blizzard"])  # type: ignore[index]
        self.assertEqual(sanitized["store_items"]["blizzard"]["31296"]["name"], "")  # type: ignore[index]
        self.assertEqual(sanitized["store_items"]["blizzard"]["31296"]["mode"], "all_5")  # type: ignore[index]
        self.assertNotIn("31295", sanitized["store_items"]["blizzard"])  # type: ignore[index]
        self.assertNotIn("31294", sanitized["store_items"]["blizzard"])  # type: ignore[index]
        self.assertIn("30060", sanitized["blizzard_gashapon"])  # type: ignore[index]
        self.assertNotIn("30991", sanitized["blizzard_gashapon"])  # type: ignore[index]
        self.assertNotIn("31298", sanitized["store_items"]["blizzard"])  # type: ignore[index]
        self.assertIn("30055", sanitized["blizzard_gashapon"])  # type: ignore[index]
        self.assertNotIn("30990", sanitized["blizzard_gashapon"])  # type: ignore[index]

        # 通过 refresh_overlay_sync 落盘并热刷内存（验证 v2 原包落盘后重读仍通过 sha256！）
        ov_bytes = json.dumps(raw_ov, ensure_ascii=False).encode("utf-8")

        def _opener(req, timeout=5.0):
            return _FakeHTTPResponse(ov_bytes, status=200)

        r = cd.refresh_overlay_sync(force=True, opener=_opener, base_url="https://mock.worker.example")
        self.assertTrue(r["ok"])
        self.assertTrue(r["updated"])
        self.assertTrue(r["disk_saved"])

        # 清空内存强制从磁盘重新加载，校验带 v2 键的落盘文件 round-trip 自洽
        cd.reset_overlay_cache()
        reloaded = cd.load_cached_overlay()
        self.assertEqual(reloaded["dict_version"], "2026-12-28.1")

        # 硬锁「只补未知、绝不覆写已知」
        self.assertIsNone(cd.lookup_overlay_store_item(31000, "blizzard"))
        self.assertIsNone(cd.lookup_overlay_store_item(1001, "ch5"))
        hit_blz = cd.lookup_overlay_store_item(31299, "blizzard")
        self.assertIsNotNone(hit_blz)
        self.assertEqual(hit_blz["gain"], 25)  # type: ignore[index]
        self.assertTrue(hit_blz["_from_crowd_overlay"])  # type: ignore[index]

        hit_ch5 = cd.lookup_overlay_store_item(99901, "ch5")
        self.assertIsNotNone(hit_ch5)
        self.assertEqual(hit_ch5["ps"], 35)  # type: ignore[index]

        self.assertIsNone(cd.lookup_overlay_blizzard_gasha(30001))
        self.assertIsNone(cd.lookup_overlay_blizzard_gasha(30071))
        g_hit = cd.lookup_overlay_blizzard_gasha(30055)
        self.assertIsNotNone(g_hit)
        self.assertEqual(g_hit[0], 95)  # type: ignore[index]
        self.assertEqual(g_hit[1], 0)  # type: ignore[index]

        # 通过 trans_id_list[0] 推算升阶
        g_trans = cd.lookup_overlay_blizzard_gasha(30123, trans_id_list=[30055, 30123])
        self.assertIsNotNone(g_trans)
        self.assertEqual(g_trans[0], 95)  # type: ignore[index]
        self.assertEqual(g_trans[1], 1)  # type: ignore[index]

        # ETag 304 复用
        seen_inm = []

        def _opener_304(req, timeout=5.0):
            seen_inm.append(req.get_header("If-none-match"))
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)

        r304 = cd.refresh_overlay_sync(force=True, opener=_opener_304, base_url="https://mock.worker.example")
        self.assertTrue(r304["ok"])
        self.assertTrue(r304["not_modified"])
        self.assertEqual(seen_inm[0], f'"{raw_ov["sha256"]}"')

        # 假 sha256 / 坏 JSON / 超 256KB 均被拦截且保留原有有效缓存
        bad_sha = dict(raw_ov)
        bad_sha["sha256"] = "0" * 64
        r_bad1 = cd.refresh_overlay_sync(
            force=True,
            opener=lambda req, timeout=5.0: _FakeHTTPResponse(json.dumps(bad_sha).encode("utf-8")),
            base_url="https://mock.worker.example",
        )
        self.assertFalse(r_bad1["ok"])
        self.assertEqual(r_bad1["reason"], "sha256_mismatch")

        r_bad2 = cd.refresh_overlay_sync(
            force=True,
            opener=lambda req, timeout=5.0: _FakeHTTPResponse(b"{broken json"),
            base_url="https://mock.worker.example",
        )
        self.assertFalse(r_bad2["ok"])
        self.assertEqual(r_bad2["reason"], "invalid_json")

        huge_ov = _sign_overlay({
            "schema": 1,
            "dict_version": "huge.1",
            "ingest_enabled": True,
            "notes": "x" * 270_000,
            "store_items": {"blizzard": {}, "ch5": {}},
            "blizzard_gashapon": {},
        })
        san_huge, stats_huge = cd.validate_and_sanitize_overlay(huge_ov)
        self.assertIsNone(san_huge)
        self.assertEqual(stats_huge["reason"], "too_large")

        # 缺 schema / 非法 schema 版本均被拒收
        no_schema = _sign_overlay({"dict_version": "x.1", "store_items": {"blizzard": {}, "ch5": {}}, "blizzard_gashapon": {}})
        san_ns, stats_ns = cd.validate_and_sanitize_overlay(no_schema)
        self.assertIsNone(san_ns)
        self.assertEqual(stats_ns["reason"], "invalid_schema")

        # 确认原有合法缓存安然无恙
        self.assertEqual(cd.lookup_overlay_store_item(31299, "blizzard")["gain"], 25)  # type: ignore[index]

    def test_store_ps_cap_delta_overlay_ocr_and_diff_grade(self) -> None:
        """商店 ps_cap_delta 全契约：overlay 白名单与区间校验、store_ocr 透传、纯 max_ps_delta 买后差分升 silver。"""
        # 1) overlay store_items 放行 ps_cap_delta in [-50, 50]，拒收越界值
        raw_ov = _sign_overlay({
            "schema": 1,
            "dict_version": "2027-01-03.9",
            "ingest_enabled": True,
            "min_client_version": "0.37.0",
            "store_items": {
                "blizzard": {
                    "39218": {"name": "烤甘薯+", "cat": "stat", "orig_price": 60, "ps_cap_delta": 10, "uses_store_ppa": False},
                    "39220": {"name": "新苦荞茶", "cat": "stat", "orig_price": 100, "mode": "random_1", "gain": 100, "ps_cap_delta": -10},
                    "39299": {"name": "越界上限", "cat": "stat", "orig_price": 60, "ps_cap_delta": 51},
                },
                "ch5": {},
            },
            "blizzard_gashapon": {},
        })
        sanitized, stats = cd.validate_and_sanitize_overlay(raw_ov)
        self.assertIsNotNone(sanitized)
        self.assertTrue(stats["ok"])
        self.assertEqual(sanitized["store_items"]["blizzard"]["39218"]["ps_cap_delta"], 10)  # type: ignore[index]
        self.assertEqual(sanitized["store_items"]["blizzard"]["39220"]["ps_cap_delta"], -10)  # type: ignore[index]
        self.assertNotIn("39299", sanitized["store_items"]["blizzard"])  # type: ignore[index]

        # 2) store_ocr 观测构建：合法 ps_cap_delta 透传，越界整条丢弃
        obs_inst = cd.CrowdDictObserver()
        obs_ok = obs_inst._handle_store_ocr(
            {
                "type": "store_ocr",
                "item_id": 39218,
                "chapter_family": "blizzard",
                "name": "烤甘薯+",
                "cat": "stamina",
                "confidence": 0.96,
                "reason": "max_ps_only",
                "ps_cap_delta": 10,
                "orig_price": 60,
                "uses_store_ppa": False,
                "round": 7,
            },
            {"chapter_cfg_id": 6, "round": 7},
        )
        self.assertEqual(len(obs_ok), 1)
        self.assertEqual(obs_ok[0]["payload"]["ps_cap_delta"], 10)

        obs_bad = obs_inst._handle_store_ocr(
            {
                "type": "store_ocr",
                "item_id": 39218,
                "chapter_family": "blizzard",
                "name": "坏甘薯",
                "cat": "stamina",
                "confidence": 0.96,
                "reason": "max_ps_only",
                "ps_cap_delta": 60,
                "orig_price": 60,
            },
            {"chapter_cfg_id": 6, "round": 7},
        )
        self.assertEqual(obs_bad, [])

        # 3) store_buy_diff 纯 max_ps_delta=+10（无属性/回体变化，即便打折 price_clean=False）应判 silver 而非 info_only
        diff_obs = obs_inst._handle_store_buy_diff(
            {
                "type": "store_buy_diff",
                "item_id": 39218,
                "atomic_clean": True,
                "chapter_family": "blizzard",
                "price_paid": 30,
                "price_clean": False,
                "ps_before": 50,
                "ps_after": 50,
                "ps_cap": 130,
                "ps_cap_before": 130,
                "ps_cap_after": 140,
                "ps_max_confirmed": True,
                "max_ps_delta": 10,
                "props_before": {},
                "props_after": {},
                "round": 7,
            },
            {"chapter_cfg_id": 6, "round": 7},
        )
        self.assertEqual(len(diff_obs), 1)
        self.assertEqual(diff_obs[0]["obs_kind"], "store_diff")
        self.assertEqual(diff_obs[0]["clean_grade"], "silver")
        self.assertEqual(diff_obs[0]["payload"]["max_ps_delta"], 10)


class TestCrowdDictFaultIsolationAndRt1Guard(unittest.TestCase):
    def test_fault_isolation_readonly_disk_timeout_and_malformed_state(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoopcoach_cd_fault_") as tmp:
            cache_p = os.path.join(tmp, "ro_overlay.json")
            audit_p = os.path.join(tmp, "ro_audit.jsonl")
            obs = cd.CrowdDictObserver(audit_path=audit_p, base_url="https://mock.worker.example")
            cfg_on = {"crowd_dict_enabled": True, "crowd_dict_install_salt": "0123456789abcdef"}

            # 1) 畸形 state 与 append_crowd_event 环形上限 16 均零崩溃
            cd.append_crowd_event(None, {"type": "store_shelf"})  # type: ignore[arg-type]
            st: dict = {}
            for i in range(25):
                cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 33000 + i})
            self.assertEqual(len(st["_crowd_events"]), 16)
            self.assertEqual(st["_crowd_events"][0]["item_id"], 33009)
            self.assertEqual(obs.drain_state_events({"_crowd_events": ["bad", 123, None]}, hud_config=cfg_on), 0)

            # 2) 网络超时零崩溃
            st2 = _make_clean_state()
            cd.append_crowd_event(st2, {"type": "store_shelf", "item_id": 33999, "price": 60})
            obs.drain_state_events(st2, hud_config=cfg_on)

            def _timeout_opener(req, timeout=5.0):
                raise TimeoutError("simulated timeout")

            r_to = obs.flush_sync(opener=_timeout_opener, hud_config=cfg_on)
            self.assertFalse(r_to["ok"])
            r_ov_to = cd.refresh_overlay_sync(force=True, opener=_timeout_opener, base_url="https://mock.worker.example", cache_path=cache_p)
            self.assertFalse(r_ov_to["ok"])

            # 3) 磁盘只读（PermissionError）时零崩溃，内存快照与上报流程均安全降级
            valid_ov = _sign_overlay(cd.build_empty_overlay(dict_version="ro.1"))
            with mock.patch.object(storage_io, "atomic_write_json", side_effect=PermissionError("read-only")), \
                 mock.patch.object(storage_io, "atomic_write_text", side_effect=PermissionError("read-only")):
                r_ro = cd.refresh_overlay_sync(
                    force=True,
                    opener=lambda req, timeout=5.0: _FakeHTTPResponse(json.dumps(valid_ov).encode("utf-8")),
                    base_url="https://mock.worker.example",
                    cache_path=cache_p,
                )
                self.assertTrue(r_ro["ok"])
                self.assertFalse(r_ro["disk_saved"])

                cd.append_crowd_event(st2, {"type": "store_shelf", "item_id": 34001, "price": 60})
                obs.drain_state_events(st2, hud_config=cfg_on)
                r_send = obs.flush_sync(
                    opener=lambda req, timeout=5.0: _FakeHTTPResponse(b'{"ok":true,"accepted":1,"deduplicated":0,"ingest_enabled":true}'),
                    hud_config=cfg_on,
                )
                self.assertTrue(r_send["ok"])
                self.assertEqual(r_send["sent"], 1)

    def test_rt1_stdlib_whitelist_and_no_cross_module_private_access(self) -> None:
        with open(os.path.join(ROOT_DIR, "packaging", "release_manifest.json"), "r", encoding="utf-8") as f:
            manifest = json.load(f)
        rt1_allowed = set(manifest["rt1_allowed_stdlib"])
        local_allowed = {"platform_compat", "storage_io", "issue_reporter", "coach_catalogs"}

        src_path = os.path.join(SRC_DIR, "crowd_dict.py")
        with open(src_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), src_path)

        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top == "__future__":
                        continue
                    self.assertIn(top, rt1_allowed | local_allowed, f"禁止导入非 rt1/白名单模块: {alias.name}")
                    if top in local_allowed:
                        aliases[alias.asname or alias.name] = top
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top == "__future__":
                    continue
                self.assertIn(top, rt1_allowed | local_allowed, f"禁止导入非 rt1/白名单模块: {node.module}")
                if top in local_allowed:
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("_"), f"禁止跨模块导入私有符号: {node.module}.{alias.name}")

        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id in aliases:
                    self.assertFalse(
                        node.attr.startswith("_"),
                        f"禁止跨模块访问私有符号: {aliases[node.value.id]}.{node.attr}",
                    )


class TestCrowdDictV11Hardening(unittest.TestCase):
    """v1.1 四刀门禁加固专项回归测试。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_on = {
            "crowd_dict_enabled": True,
            "crowd_install_salt": "a1b2c3d4e5f60708",
        }
        self.obs = cd.CrowdDictObserver(
            audit_path=os.path.join(self.tmp.name, "audit.jsonl"),
        )

    def test_v11_ps_max_unconfirmed_120_cap_and_full_stamina_zero_delta(self) -> None:
        # 1) 未确认真实 ps_max（默认 130）时：31002 喝药 49->120（实收71!=78）严判不干净、0 冲突
        st_unconf = _make_clean_state(ps_max=130, store_extra_effect_pct=12)
        st_unconf["_ps_max_confirmed"] = False
        cd.append_crowd_event(st_unconf, {
            "type": "store_buy_diff",
            "item_id": 31002,
            "atomic_clean": True,
            "ps_before": 49,
            "ps_after": 120,
            "ps_cap_after": 130,
            "ps_max_confirmed": False,
        })
        self.assertEqual(self.obs.drain_state_events(st_unconf, hud_config=self.cfg_on), 0)

        # 2) 未确认真实 ps_max 时：31001 满体 120->120 喝药（delta=0）同样不报 ps_zero_expected
        cd.append_crowd_event(st_unconf, {
            "type": "store_buy_diff",
            "item_id": 31001,
            "atomic_clean": True,
            "ps_before": 120,
            "ps_after": 120,
            "ps_cap_after": 130,
            "ps_max_confirmed": False,
        })
        self.assertEqual(self.obs.drain_state_events(st_unconf, hud_config=self.cfg_on), 0)

        # 3) 即使已确认 ps_max=130，满体 130->130 喝 31001 也不报 ps_zero_expected
        st_conf = _make_clean_state(ps_max=130, store_extra_effect_pct=12)
        st_conf["_ps_max_confirmed"] = True
        cd.append_crowd_event(st_conf, {
            "type": "store_buy_diff",
            "item_id": 31001,
            "atomic_clean": True,
            "ps_before": 130,
            "ps_after": 130,
            "ps_cap_after": 130,
            "ps_max_confirmed": True,
        })
        self.assertEqual(self.obs.drain_state_events(st_conf, hud_config=self.cfg_on), 0)

        # 4) 未知项 30057/30059（保留的 2★ 白神待采项）未确认上限触达 120 时降级 info_only；确认 130 后 49->119 才允许 gold
        cd.append_crowd_event(st_unconf, {
            "type": "store_buy_diff",
            "item_id": 30057,
            "atomic_clean": True,
            "ps_before": 27,
            "ps_after": 120,
            "ps_cap_after": 130,
            "ps_max_confirmed": False,
        })
        self.assertEqual(self.obs.drain_state_events(st_unconf, hud_config=self.cfg_on), 1)
        self.assertEqual(self.obs.peek_queue()[-1]["clean_grade"], "info_only")

        cd.append_crowd_event(st_conf, {
            "type": "store_buy_diff",
            "item_id": 30059,
            "atomic_clean": True,
            "ps_before": 49,
            "ps_after": 119,
            "ps_cap_after": 130,
            "ps_max_confirmed": True,
        })
        self.assertEqual(self.obs.drain_state_events(st_conf, hud_config=self.cfg_on), 1)
        self.assertEqual(self.obs.peek_queue()[-1]["clean_grade"], "gold")

    def test_v11_blizzard_store_split_floor_and_rarity_buckets_online_cases(self) -> None:
        # 精确反算单点验算
        self.assertEqual(cd.invert_split_floor_interval(75, 78, 12), (40, 40))
        self.assertEqual(cd.invert_split_floor_interval(113, 78, 12), (60, 60))
        self.assertEqual(cd.invert_split_floor_interval(31, 48, 12), (20, 20))
        self.assertEqual(cd.invert_split_floor_interval(61, 43, 12), (40, 40))
        self.assertEqual(cd.invert_split_floor_interval(95, 48, 12), (60, 60))
        self.assertEqual(cd.invert_split_floor_interval(85, 43, 0), (60, 60))
        self.assertEqual(cd.invert_split_floor_interval(48, 20, 0), (40, 40))

        # 线上 7 台设备真实案例回放：全部应 0 冲突
        online_cases = [
            # (iid, stat_id, delta, sppa_map, eff66)
            (31028, 103, 75, {2: 83, 3: 78, 4: 78, 5: 78}, 12),   # e81a42 R42 紫+
            (31029, 103, 113, {2: 83, 3: 78, 4: 78, 5: 78}, 12),  # e81a42 R42 金++
            (31024, 102, 75, {2: 83, 3: 78, 4: 78, 5: 78}, 12),   # bde56b R42 紫+
            (31032, 105, 75, {2: 78, 3: 78, 4: 73, 5: 73}, 12),   # 977af8 R42 紫+
            (31036, 104, 75, {2: 78, 3: 78, 4: 73, 5: 73}, 12),   # 977af8 R42 紫+
            (31028, 103, 61, {2: 48, 3: 43, 4: 43, 5: 43}, 12),   # 1f98a1 R44 紫+
            (31027, 103, 31, {2: 48, 3: 43, 4: 43, 5: 43}, 12),   # 103d3f R28 蓝
            (31021, 101, 95, {2: 53, 3: 48, 4: 48, 5: 48}, 12),   # 614243 R35 金++
            (31033, 105, 85, {2: 48, 3: 43, 4: 43, 5: 43}, 0),    # 081541 R24 金++
            (31028, 103, 48, {2: 25, 3: 20, 4: 20, 5: 20}, 0),    # 081541 R29 紫+
        ]
        for iid, sid, delta, sppa, e66 in online_cases:
            st = _make_clean_state(store_ppa=sppa, store_extra_effect_pct=e66)
            cd.append_crowd_event(st, {
                "type": "store_buy_diff",
                "item_id": iid,
                "atomic_clean": True,
                "props_before": {sid: 400},
                "props_after": {sid: 400 + delta},
                "prop_max_after": {sid: 1600},
            })
            self.assertEqual(
                self.obs.drain_state_events(st, hud_config=self.cfg_on),
                0,
                f"线上实机真值样本不应误报冲突: iid={iid} delta={delta} sppa={sppa} e66={e66}",
            )

        # 目录稀有度桶位抽检
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31019]["ppa_bucket"], 2)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31020]["ppa_bucket"], 3)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31021]["ppa_bucket"], 4)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31041]["ppa_bucket"], 4)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31204]["ppa_bucket"], 4)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31206]["ppa_bucket"], 4)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31223]["ppa_bucket"], 3)
        self.assertEqual(cc.BLIZZARD_STORE_ITEM_CATALOG[31224]["ppa_bucket"], 4)

    def test_v11_gasha_ocr_polluted_title_and_approx_reason_blocked(self) -> None:
        st = _make_clean_state()
        dirty_titles = ["# 30319", "# 30312", "# 彐0彐13", "彐0彐04", "彐01 2 1", "30303", "未知#35106卡"]
        for i, bad_t in enumerate(dirty_titles):
            cid_i = 35100 + i
            self.assertTrue(cd.is_polluted_gasha_ocr_title(bad_t, cfg_id=cid_i), f"应识别脏标题: {bad_t}")
            cd.append_crowd_event(st, {
                "type": "gasha_ocr",
                "cfg_id": cid_i,
                "base_cfg_id": 95,
                "upgrade_tier": 0,
                "confidence": 0.94,
                "title": bad_t,
                "reason": "minigame_boost_95_96",
            })
        # 近似兜底 reason 同样拦截
        cd.append_crowd_event(st, {
            "type": "gasha_ocr",
            "cfg_id": 30304,
            "base_cfg_id": 1127,
            "upgrade_tier": 0,
            "confidence": 0.94,
            "title": "极寒苦行",
            "reason": "recommended_two_stats_approx",
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 干净精确标题放行
        self.assertFalse(cd.is_polluted_gasha_ocr_title("小游戏强化", cfg_id=30055))
        cd.append_crowd_event(st, {
            "type": "gasha_ocr",
            "cfg_id": 30055,
            "base_cfg_id": 95,
            "upgrade_tier": 1,
            "confidence": 0.94,
            "title": "小游戏强化",
            "reason": "minigame_boost_95_96",
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 1)

    def test_v11_shirakami_known_store_items_skipped_while_unverified_kept(self) -> None:
        st = _make_clean_state()
        # 已实锤白神 0★ 四系与 2★ 30063 在货架与购买差分均静默跳过
        cd.append_crowd_event(st, {
            "type": "store_shelf",
            "items": [
                {"item_id": 30007, "price": 0},
                {"item_id": 30021, "price": 0},
                {"item_id": 30035, "price": 0},
                {"item_id": 30049, "price": 0},
                {"item_id": 30063, "price": 30},
            ],
        })
        cd.append_crowd_event(st, {
            "type": "store_buy_diff",
            "item_id": 30063,
            "atomic_clean": True,
            "ps_before": 40,
            "ps_after": 110,
            "ps_cap_after": 130,
            "ps_max_confirmed": True,
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 未完全实锤的 2★ 白神 30057/30059/30061 保留采集
        cd.append_crowd_event(st, {
            "type": "store_shelf",
            "items": [
                {"item_id": 30057, "price": 30},
                {"item_id": 30059, "price": 30},
                {"item_id": 30061, "price": 30},
            ],
        })
        self.assertEqual(self.obs.drain_state_events(st, hud_config=self.cfg_on), 3)

    def test_v11_review_tool_dirty_ocr_pagination_and_silver_display(self) -> None:
        import importlib.util

        script_path = os.path.join(ROOT_DIR, "scripts", "review_crowd_dict.py")
        if not os.path.isfile(script_path):
            self.skipTest("scripts/review_crowd_dict.py 仅在私有运维仓存在")

        spec = importlib.util.spec_from_file_location(
            "review_crowd_dict_mod",
            script_path,
        )
        rcd = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(rcd)

        # 1) 审核台自动剔除遮挡脏标题样本，解除假 VARIANCE_WARNING（非雪原专属新蛋段正常晋升 HIGH_CONFIDENCE）
        cand_ocr = {
            "obs_key": "gasha:blizzard:30055",
            "obs_kind": "gasha_ocr",
            "chapter_family": "blizzard",
            "total_rows": 4,
            "distinct_devices": 4,
            "distinct_ip_days": 3,
            "gold_count": 4,
            "samples": [
                {"device_hash": "d1", "ip_day_hash": "i1", "clean_grade": "gold", "payload": {"base_cfg_id": 95, "upgrade_tier": 0, "confidence": 0.94, "title": "小游戏强化", "reason": "minigame_boost_95_96"}},
                {"device_hash": "d2", "ip_day_hash": "i2", "clean_grade": "gold", "payload": {"base_cfg_id": 95, "upgrade_tier": 0, "confidence": 0.94, "title": "小游戏强化", "reason": "minigame_boost_95_96"}},
                {"device_hash": "d3", "ip_day_hash": "i3", "clean_grade": "gold", "payload": {"base_cfg_id": 95, "upgrade_tier": 0, "confidence": 0.94, "title": "小游戏强化", "reason": "minigame_boost_95_96"}},
                {"device_hash": "baac71", "ip_day_hash": "i4", "clean_grade": "gold", "payload": {"base_cfg_id": 96, "upgrade_tier": 1, "confidence": 0.94, "title": "# 30055", "reason": "minigame_boost_95_96"}},
            ],
        }
        ev_ocr = rcd.evaluate_candidate_group(cand_ocr, min_devices=3, min_ip_days=2)
        self.assertEqual(ev_ocr["verdict"], "HIGH_CONFIDENCE")
        self.assertEqual(ev_ocr["filtered_dirty_ocr"], 1)

        # 1b) 雪原专属新蛋族 30301~30336 硬隔离：纯 OCR 映射老 ID (<30000) 严禁晋升 HIGH_CONFIDENCE 或生成 overlay
        cand_wind = {
            "obs_key": "gasha:blizzard:30306",
            "obs_kind": "gasha_ocr",
            "chapter_family": "blizzard",
            "total_rows": 4,
            "distinct_devices": 4,
            "distinct_ip_days": 3,
            "gold_count": 4,
            "samples": [
                {"device_hash": f"d{k}", "ip_day_hash": f"i{k}", "clean_grade": "gold", "payload": {"base_cfg_id": 3, "upgrade_tier": 0, "confidence": 0.94, "title": "风雪强训", "reason": "all_stat_1_2_3"}}
                for k in range(4)
            ],
        }
        ev_wind = rcd.evaluate_candidate_group(cand_wind, min_devices=3, min_ip_days=2)
        rcd.cross_verify_gasha_candidates([ev_wind])
        self.assertEqual(ev_wind["verdict"], "PENDING_MORE_SAMPLES")
        self.assertIsNone(ev_wind["proposed_overlay"])
        self.assertIn("隔离护栏", ev_wind["cross_verify_note"])

        # 1c) gasha_ocr × gasha_diff 双因子交叉打假：双推 OCR 被实买单维差分打假；老训练增强被实买雪原新状态 99008 打假
        cand_ice_ocr = {
            "obs_key": "gasha:blizzard:30302",
            "obs_kind": "gasha_ocr",
            "chapter_family": "blizzard",
            "total_rows": 3,
            "distinct_devices": 3,
            "distinct_ip_days": 2,
            "gold_count": 3,
            "samples": [
                {"device_hash": f"d{k}", "ip_day_hash": f"i{k}", "clean_grade": "gold", "payload": {"base_cfg_id": 1126, "upgrade_tier": 0, "confidence": 0.94, "title": "推荐属性+", "reason": "recommended_two_stats"}}
                for k in range(3)
            ],
        }
        cand_ice_diff = {
            "obs_key": "gasha:blizzard:30302",
            "obs_kind": "gasha_diff",
            "chapter_family": "blizzard",
            "total_rows": 2,
            "distinct_devices": 2,
            "distinct_ip_days": 2,
            "gold_count": 0,
            "silver_count": 2,
            "samples": [
                {"device_hash": "d1", "ip_day_hash": "i1", "clean_grade": "silver", "payload": {"cfg_id": 30302, "clean_stat": True, "stat_deltas": {"104": 78}}},
                {"device_hash": "d2", "ip_day_hash": "i2", "clean_grade": "silver", "payload": {"cfg_id": 30302, "clean_stat": True, "stat_deltas": {"102": 64}}},
            ],
        }
        ev_ice_ocr = rcd.evaluate_candidate_group(cand_ice_ocr, min_devices=3, min_ip_days=2)
        ev_ice_diff = rcd.evaluate_candidate_group(cand_ice_diff, min_devices=3, min_ip_days=2)
        rcd.cross_verify_gasha_candidates([ev_ice_ocr, ev_ice_diff])
        self.assertEqual(ev_ice_ocr["verdict"], "VARIANCE_WARNING")
        self.assertIsNone(ev_ice_ocr["proposed_overlay"])
        self.assertIn("双因子打假", ev_ice_ocr["cross_verify_note"])
        self.assertEqual((ev_ice_ocr.get("gasha_diff_summary") or {}).get("major_dim_counts"), [1])

        cand_st_ocr = {
            "obs_key": "gasha:blizzard:30312",
            "obs_kind": "gasha_ocr",
            "chapter_family": "blizzard",
            "total_rows": 3,
            "distinct_devices": 3,
            "distinct_ip_days": 2,
            "gold_count": 3,
            "samples": [
                {"device_hash": f"d{k}", "ip_day_hash": f"i{k}", "clean_grade": "gold", "payload": {"base_cfg_id": 33, "upgrade_tier": 0, "confidence": 0.94, "title": "苦寒训练", "reason": "train_enhance_perm"}}
                for k in range(3)
            ],
        }
        cand_st_diff = {
            "obs_key": "gasha:blizzard:30312",
            "obs_kind": "gasha_diff",
            "chapter_family": "blizzard",
            "total_rows": 2,
            "distinct_devices": 2,
            "distinct_ip_days": 2,
            "gold_count": 0,
            "silver_count": 2,
            "samples": [
                {"device_hash": "d1", "ip_day_hash": "i1", "clean_grade": "silver", "payload": {"cfg_id": 30312, "clean_stat": True, "states_added": [99008]}},
            ],
        }
        ev_st_ocr = rcd.evaluate_candidate_group(cand_st_ocr, min_devices=3, min_ip_days=2)
        ev_st_diff = rcd.evaluate_candidate_group(cand_st_diff, min_devices=3, min_ip_days=2)
        rcd.cross_verify_gasha_candidates([ev_st_ocr, ev_st_diff])
        self.assertEqual(ev_st_ocr["verdict"], "VARIANCE_WARNING")
        self.assertIn("双因子打假", ev_st_ocr["cross_verify_note"])
        self.assertIn("99008", ev_st_ocr["cross_verify_note"])
        rep_gasha = rcd.format_review_report([ev_st_ocr], {"dict_version": "0"}, use_color=False)
        self.assertIn("扭蛋差分摘要", rep_gasha)
        self.assertIn("双因子打假", rep_gasha)

        # 1d) 客户端上报侧 _handle_gasha_ocr 硬隔离：拦截 30301~30336 映向老 ID (<30000)，放行 30055
        obs = cd.CrowdDictObserver()
        self.assertEqual(
            obs._handle_gasha_ocr(
                {"cfg_id": 30306, "base_cfg_id": 3, "upgrade_tier": 0, "confidence": 0.94, "title": "风雪强训", "reason": "all_stat_1_2_3", "chapter_cfg_id": 6},
                {"chapter_cfg_id": 6},
            ),
            [],
        )
        ok_30055 = obs._handle_gasha_ocr(
            {"cfg_id": 30055, "base_cfg_id": 95, "upgrade_tier": 0, "confidence": 0.94, "title": "小游戏强化", "reason": "minigame_boost_95_96", "chapter_cfg_id": 6},
            {"chapter_cfg_id": 6},
        )
        self.assertEqual(len(ok_30055), 1)

        # 历史旧版误把《极寒苦行》标 recommended_two_stats 的样本同样不得进 HIGH_CONFIDENCE
        cand_kuxing = {
            "obs_key": "gasha:blizzard:30304",
            "obs_kind": "gasha_ocr",
            "chapter_family": "blizzard",
            "total_rows": 3,
            "distinct_devices": 3,
            "distinct_ip_days": 2,
            "gold_count": 3,
            "samples": [
                {"device_hash": f"d{k}", "ip_day_hash": f"i{k}", "clean_grade": "gold", "payload": {"base_cfg_id": 1127, "upgrade_tier": 0, "confidence": 0.94, "title": "极寒苦行", "reason": "recommended_two_stats"}}
                for k in range(3)
            ],
        }
        ev_kx = rcd.evaluate_candidate_group(cand_kuxing, min_devices=3, min_ip_days=2)
        self.assertEqual(ev_kx["verdict"], "INFO_ONLY")
        self.assertIsNone(ev_kx["proposed_overlay"])

        # 2) 单条 silver 样本绝不显示 `UNIQUE 唯一解=97`
        cand_silver = {
            "obs_key": "store:blizzard:31220",
            "obs_kind": "store_diff",
            "chapter_family": "blizzard",
            "total_rows": 6,
            "distinct_devices": 6,
            "distinct_ip_days": 3,
            "gold_count": 0,
            "silver_count": 1,
            "samples": [
                {"device_hash": "d1", "ip_day_hash": "i1", "clean_grade": "silver", "payload": {"base_lo": 97, "base_hi": 97}},
            ],
        }
        ev_silver = rcd.evaluate_candidate_group(cand_silver)
        rep = rcd.format_review_report([ev_silver], {"dict_version": "0"}, use_color=False, truncated_kinds=["unknown_id"])
        self.assertNotIn("UNIQUE 唯一解=97", rep)
        self.assertIn("待复核(仅silver/无gold", rep)
        self.assertIn("存在截断: unknown_id", rep)

        # 3) get_all_candidates 未传 kind 时按 4 类分拉去重并聚合 truncated_kinds
        client = rcd.WorkerAdminClient("https://example.invalid", "k")
        seen_kinds: list[str] = []

        def fake_get_candidates(*, days=14, kind="", conflict_only=False, obs_key="", limit=500, sample_limit=50):
            seen_kinds.append(kind)
            return {
                "ok": True,
                "active_overlay": {"dict_version": "0"},
                "truncated": (kind == "unknown_id"),
                "candidates": [{"obs_key": f"k:{kind}:1", "obs_kind": kind, "chapter_family": "blizzard", "samples": []}],
            }, ""

        client.get_candidates = fake_get_candidates  # type: ignore[method-assign]
        merged, err = client.get_all_candidates(days=14)
        self.assertEqual(err, "")
        self.assertEqual(
            seen_kinds,
            [
                "store_diff",
                "store_ocr",
                "gasha_ocr",
                "gasha_diff",
                "gasha_card",
                "event_branch_diff",
                "wish_task_obs",
                "unknown_id",
            ],
        )
        self.assertEqual(len(merged["candidates"]), 8)
        self.assertEqual(merged["truncated_kinds"], ["unknown_id"])


class TestStoreOcrAndDualFactorConvergence(unittest.TestCase):
    """验证 store_ocr 白名单、overlay 随机区间 Schema 扩展、双因子交叉印证与纯日志随机分布候选。"""

    def test_store_ocr_whitelist_filters_and_overlay_range_schema(self) -> None:
        obs = cd.CrowdDictObserver(
            audit_path=os.path.join(tempfile.gettempdir(), "lqsn_test_store_ocr_audit.jsonl"),
        )
        st = {"chapter_cfg_id": 6, "round": 6}

        # 1) 合法未知随机区间商品 -> 入队 store_ocr
        good_ev = {
            "type": "store_ocr",
            "item_id": 39216,
            "name": "拉丝昆布汁",
            "cat": "stat",
            "mode": "random_1",
            "gain": 55,
            "gain_min": 30,
            "gain_max": 80,
            "orig_price": 50,
            "uses_store_ppa": True,
            "ppa_bucket": 4,
            "is_probabilistic": True,
            "confidence": 0.96,
            "reason": "random_1_range",
            "round": 6,
        }
        items = obs._build_observations_from_event(good_ev, st)
        self.assertEqual(len(items), 1)
        clean, rsn = cd._sanitize_and_validate_observe_item(items[0])
        self.assertIsNotNone(clean, rsn)
        self.assertEqual(clean["obs_kind"], "store_ocr")
        self.assertEqual(clean["obs_key"], "store:blizzard:39216")
        self.assertEqual(clean["payload"]["gain_min"], 30)
        self.assertEqual(clean["payload"]["gain_max"], 80)
        self.assertTrue(clean["payload"]["is_probabilistic"])

        # 2) 脏标题 / 近似原因 / 低置信 / 静态已知商品 / 隐私路径 全部拦截
        self.assertEqual(obs._build_observations_from_event(dict(good_ev, name="#39216"), st), [])
        self.assertEqual(obs._build_observations_from_event(dict(good_ev, name="先买①大乐透"), st), [])
        self.assertEqual(obs._build_observations_from_event(dict(good_ev, reason="unparsed_side_effect_approx"), st), [])
        self.assertEqual(obs._build_observations_from_event(dict(good_ev, confidence=0.72), st), [])
        self.assertEqual(obs._build_observations_from_event(dict(good_ev, item_id=31216), st), [])  # 静态已收录
        bad_priv = obs._build_observations_from_event(dict(good_ev, name="C:\\Users\\bob\\item"), st)
        if bad_priv:
            c_priv, _ = cd._sanitize_and_validate_observe_item(bad_priv[0])
            self.assertIsNone(c_priv)

        # 3) overlay.json schema:1 放行 gain_min / gain_max / is_probabilistic 并拦截非法区间
        ov_entry = {
            "name": "测试昆布汁",
            "cat": "stat",
            "orig_price": 50,
            "mode": "random_1",
            "stat": 0,
            "gain": 55,
            "gain_min": 30,
            "gain_max": 80,
            "uses_store_ppa": True,
            "ppa_bucket": 4,
            "is_probabilistic": True,
            "desc": "随机1属性+30~80",
        }
        valid_res = cd._validate_single_store_overlay_entry("39216", ov_entry)
        self.assertIsNotNone(valid_res)
        self.assertTrue(cd.is_known_probabilistic_store_item(39216, valid_res[1]))
        # 非法 gain_min > gain_max 拦截
        self.assertIsNone(
            cd._validate_single_store_overlay_entry("39216", dict(ov_entry, gain_min=90, gain_max=30))
        )

        # 雪原商店第 5 桶 ppa_bucket=5 必须在 store_ocr 与 overlay 校验双侧放行，>=6 仍拦截
        ev_b5 = dict(good_ev, ppa_bucket=5)
        items_b5 = obs._build_observations_from_event(ev_b5, st)
        self.assertEqual(len(items_b5), 1)
        clean_b5, rsn_b5 = cd._sanitize_and_validate_observe_item(items_b5[0])
        self.assertIsNotNone(clean_b5, rsn_b5)
        self.assertEqual(clean_b5["payload"]["ppa_bucket"], 5)
        self.assertEqual(obs._build_observations_from_event(dict(good_ev, ppa_bucket=6), st), [])
        self.assertIsNotNone(cd._validate_single_store_overlay_entry("39216", dict(ov_entry, ppa_bucket=5)))
        self.assertIsNone(cd._validate_single_store_overlay_entry("39216", dict(ov_entry, ppa_bucket=6)))

    def test_review_dual_factor_convergence_and_side_effect_veto(self) -> None:
        try:
            import scripts.review_crowd_dict as rcd
        except ImportError:
            self.skipTest("scripts.review_crowd_dict not present in public repo")

        def _make_ocr_cand(iid: int, n_devs: int = 3) -> dict:
            samples = [
                {
                    "device_hash": f"dev_ocr_{i}",
                    "ip_day_hash": f"ip_{i % 2}",
                    "clean_grade": "gold",
                    "app_version": "0.33.0",
                    "payload": {
                        "item_id": iid,
                        "name": "测试昆布汁",
                        "cat": "stat",
                        "mode": "random_1",
                        "gain": 55,
                        "gain_min": 30,
                        "gain_max": 80,
                        "orig_price": 50,
                        "uses_store_ppa": True,
                        "ppa_bucket": 4,
                        "is_probabilistic": True,
                        "confidence": 0.96,
                        "reason": "random_1_range",
                    },
                }
                for i in range(n_devs)
            ]
            return {
                "obs_key": f"store:blizzard:{iid}",
                "obs_kind": "store_ocr",
                "chapter_family": "blizzard",
                "distinct_devices": n_devs,
                "distinct_ip_days": 2,
                "gold_count": n_devs,
                "samples": samples,
            }

        # 1) 仅有 store_ocr 无 store_diff -> 保持 PENDING_MORE_SAMPLES，不盲推 HIGH_CONFIDENCE
        ev_only = [rcd.evaluate_candidate_group(_make_ocr_cand(39216))]
        rcd.cross_verify_store_candidates(ev_only)
        self.assertEqual(ev_only[0]["verdict"], "PENDING_MORE_SAMPLES")
        self.assertIsNone(ev_only[0]["proposed_overlay"])

        # 2) 双因子正常收敛：store_ocr + 2 条落入 [30, 80] 的干净实买 store_diff -> HIGH_CONFIDENCE
        diff_ok = {
            "obs_key": "store:blizzard:39216",
            "obs_kind": "store_diff",
            "chapter_family": "blizzard",
            "distinct_devices": 2,
            "distinct_ip_days": 2,
            "gold_count": 2,
            "samples": [
                {
                    "device_hash": "buy_1",
                    "ip_day_hash": "bip_1",
                    "clean_grade": "gold",
                    "payload": {"item_id": 39216, "stat_deltas": {"101": 45}, "base_lo": 45, "base_hi": 45},
                },
                {
                    "device_hash": "buy_2",
                    "ip_day_hash": "bip_2",
                    "clean_grade": "gold",
                    "payload": {"item_id": 39216, "stat_deltas": {"103": 72}, "base_lo": 72, "base_hi": 72},
                },
            ],
        }
        ev_pair = [
            rcd.evaluate_candidate_group(_make_ocr_cand(39216)),
            rcd.evaluate_candidate_group(diff_ok),
        ]
        rcd.cross_verify_store_candidates(ev_pair)
        self.assertEqual(ev_pair[0]["verdict"], "HIGH_CONFIDENCE")
        prop = ev_pair[0]["proposed_overlay"]
        self.assertIsNotNone(prop)
        self.assertEqual(prop["entry"]["gain"], 55)
        self.assertEqual(prop["entry"]["gain_min"], 30)
        self.assertEqual(prop["entry"]["gain_max"], 80)
        self.assertTrue(prop["entry"]["is_probabilistic"])
        # 确认构造出的草案能通过严格签名与白名单校验
        signed, _ = rcd.build_signed_overlay_payload(
            dict_version="2026.12.30.1",
            store_items={"blizzard": {prop["id_str"]: prop["entry"]}, "ch5": {}},
            blizzard_gashapon={},
        )
        self.assertEqual(signed["schema"], 1)

        # 3) 副作用硬拦截：store_diff 检出未声明 ps_delta=-10 或 states_added -> VARIANCE_WARNING
        diff_side = {
            "obs_key": "store:blizzard:39217",
            "obs_kind": "store_diff",
            "chapter_family": "blizzard",
            "distinct_devices": 1,
            "distinct_ip_days": 1,
            "gold_count": 1,
            "samples": [
                {
                    "device_hash": "buy_x",
                    "ip_day_hash": "bip_x",
                    "clean_grade": "gold",
                    "payload": {
                        "item_id": 39217,
                        "stat_deltas": {"101": 50},
                        "base_lo": 50,
                        "base_hi": 50,
                        "ps_delta": -10,
                        "states_added": [9001],
                    },
                },
            ],
        }
        ev_side = [
            rcd.evaluate_candidate_group(_make_ocr_cand(39217)),
            rcd.evaluate_candidate_group(diff_side),
        ]
        rcd.cross_verify_store_candidates(ev_side)
        self.assertEqual(ev_side[0]["verdict"], "VARIANCE_WARNING")
        self.assertIsNone(ev_side[0]["proposed_overlay"])
        self.assertIn("未声明副作用", ev_side[0]["cross_verify_note"])

        # 4) 纯 store_diff 随机单维分布估计：12 条跨 6 设备 -> PROBABILISTIC_CANDIDATE（绝不自动推 overlay）
        vals = [32, 38, 42, 46, 51, 54, 58, 61, 65, 70, 74, 79]
        diff_prob = {
            "obs_key": "store:blizzard:39218",
            "obs_kind": "store_diff",
            "chapter_family": "blizzard",
            "distinct_devices": 6,
            "distinct_ip_days": 4,
            "gold_count": 12,
            "samples": [
                {
                    "device_hash": f"pdev_{i % 6}",
                    "ip_day_hash": f"pip_{i % 4}",
                    "clean_grade": "gold",
                    "payload": {
                        "item_id": 39218,
                        "stat_deltas": {str(101 + (i % 6)): v},
                        "base_lo": v,
                        "base_hi": v,
                    },
                }
                for i, v in enumerate(vals)
            ],
        }
        ev_prob = [rcd.evaluate_candidate_group(diff_prob)]
        rcd.cross_verify_store_candidates(ev_prob)
        self.assertEqual(ev_prob[0]["verdict"], "PROBABILISTIC_CANDIDATE")
        self.assertIsNone(ev_prob[0]["proposed_overlay"])
        pe = ev_prob[0]["probabilistic_estimate"]
        self.assertEqual(pe["obs_min"], 32)
        self.assertEqual(pe["obs_max"], 79)
        self.assertTrue(50.0 <= pe["trimmed_mean"] <= 60.0)
        rep_txt = rcd.format_review_report(ev_prob, {"dict_version": "1"}, use_color=False)
        self.assertIn("PROBABILISTIC_CANDIDATE", rep_txt)

    def test_hud_status_placeholder_titles_and_aurora_30309_catalog(self) -> None:
        for bad_t in ("识卡中", "识卡中...", "识别中", "解析中", "加载中"):
            self.assertTrue(
                cd.is_polluted_gasha_ocr_title(bad_t, cfg_id=30320),
                f"gasha 应拦截 HUD 占位状态字: {bad_t}",
            )
            self.assertTrue(
                cd.is_polluted_store_ocr_title(bad_t, item_id=31220),
                f"store 应拦截 HUD 占位状态字: {bad_t}",
            )
        # 正常词条不受影响
        self.assertFalse(cd.is_polluted_gasha_ocr_title("极光献祭", cfg_id=30309))
        self.assertFalse(cd.is_polluted_store_ocr_title("拉丝昆布汁", item_id=31216))

        # 雪原「极光献祭」30309 静态映射与 +12/+24 升阶全覆盖
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30309), (30901, 0))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30321), (30901, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30333), (30901, 2))
        self.assertEqual(
            cc.resolve_blizzard_gashapon_base_and_tier(30321, trans_id_list=[30309, 30321]),
            (30901, 1),
        )

    def test_review_min_version_filter_and_ppa_bucket_5(self) -> None:
        try:
            import scripts.review_crowd_dict as rcd
        except ImportError:
            self.skipTest("scripts.review_crowd_dict not present in public repo")

        # 1) --min-version 过滤老版本脏样本并准确重算聚合计数
        cands = [
            {
                "obs_key": "store:blizzard:31028",
                "obs_kind": "store_diff",
                "chapter_family": "blizzard",
                "total_rows": 2,
                "distinct_devices": 2,
                "distinct_ip_days": 2,
                "gold_count": 2,
                "conflict_count": 2,
                "latest_day": "2026-12-29",
                "samples": [
                    {"app_version": "0.33.0", "device_hash": "d1", "ip_day_hash": "i1", "clean_grade": "gold", "conflict_local": 1, "day": "2026-12-29", "payload": {}},
                    {"app_version": "0.33.0", "device_hash": "d2", "ip_day_hash": "i2", "clean_grade": "gold", "conflict_local": 1, "day": "2026-12-29", "payload": {}},
                ],
            },
            {
                "obs_key": "gasha:blizzard:30309",
                "obs_kind": "gasha_ocr",
                "chapter_family": "blizzard",
                "total_rows": 3,
                "distinct_devices": 3,
                "distinct_ip_days": 3,
                "gold_count": 3,
                "conflict_count": 0,
                "latest_day": "2026-12-31",
                "samples": [
                    {"app_version": "0.33.0", "device_hash": "old1", "ip_day_hash": "oi1", "clean_grade": "gold", "conflict_local": 0, "day": "2026-12-28", "payload": {"base_cfg_id": 1125, "upgrade_tier": 0, "title": "极光献祭", "confidence": 0.94}},
                    {"app_version": "0.34.1", "device_hash": "new1", "ip_day_hash": "ni1", "clean_grade": "gold", "conflict_local": 0, "day": "2026-12-30", "payload": {"base_cfg_id": 30901, "upgrade_tier": 0, "title": "极光献祭", "confidence": 0.94}},
                    {"app_version": "0.34.2", "device_hash": "new2", "ip_day_hash": "ni2", "clean_grade": "gold", "conflict_local": 0, "day": "2026-12-31", "payload": {"base_cfg_id": 30901, "upgrade_tier": 0, "title": "极光献祭", "confidence": 0.94}},
                ],
            },
        ]
        kept = rcd.filter_candidates_by_min_version(cands, "0.34.0")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["obs_key"], "gasha:blizzard:30309")
        self.assertEqual(kept[0]["total_rows"], 2)
        self.assertEqual(kept[0]["distinct_devices"], 2)
        self.assertEqual(kept[0]["latest_day"], "2026-12-31")
        self.assertEqual(kept[0]["app_versions"], ["0.34.1", "0.34.2"])
        rep_min = rcd.format_review_report([], {"dict_version": "0"}, use_color=False, min_version="0.34.0")
        self.assertIn(">=v0.34.0", rep_min)

        # 2) 审核台严格校验与构造提案放行 ppa_bucket=5、拦截 ppa_bucket=6
        good_entry = {
            "name": "雪原彩卡新品",
            "cat": "stat",
            "orig_price": 120,
            "mode": "random_1",
            "gain": 70,
            "ppa_bucket": 5,
            "uses_store_ppa": True,
        }
        rcd._strict_validate_overlay_enums({"blizzard": {"39999": good_entry}, "ch5": {}}, {})
        bad_entry = dict(good_entry, ppa_bucket=6)
        with self.assertRaises(ValueError):
            rcd._strict_validate_overlay_enums({"blizzard": {"39999": bad_entry}, "ch5": {}}, {})
        built = rcd._build_store_overlay_from_ocr_consensus(
            39999,
            "blizzard",
            {
                "name": "雪原彩卡新品",
                "cat": "stat",
                "mode": "random_1",
                "gain": 70,
                "orig_price": 120,
                "uses_store_ppa": True,
                "ppa_bucket": 5,
            },
        )
        self.assertIsNotNone(built)
        self.assertEqual(built["ppa_bucket"], 5)


class TestCrowdDictV2DataPackAndGashaSpecs(unittest.TestCase):
    """刀 1 专项单测：统一 Data Pack 骨架、per_stat_gain 零腰斩转译、精确 cfg_id 优先与新观测白名单。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.reset_overlay_cache()

    def tearDown(self) -> None:
        cd.reset_overlay_cache()
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        self._tmp.cleanup()

    def _load_overlay_into_cache(self, raw_ov: dict) -> dict:
        signed = _sign_overlay(raw_ov)
        ov_bytes = json.dumps(signed, ensure_ascii=False).encode("utf-8")

        def _opener(req, timeout=5.0):
            return _FakeHTTPResponse(ov_bytes, status=200)

        res = cd.refresh_overlay_sync(force=True, opener=_opener, base_url="https://mock.worker.example")
        self.assertTrue(res["ok"], f"refresh_overlay_sync failed: {res}")
        return signed

    def test_unified_data_pack_validation_and_bad_item_isolation(self) -> None:
        raw_ov = _sign_overlay({
            "schema": 1,
            "dict_version": "2027-01-02.1",
            "ingest_enabled": True,
            "min_client_version": "0.34.0",
            "published_at": "2027-01-02T16:00:00+08:00",
            "notes": "统一 Data Pack 测试",
            "sig": "ed25519:dGVzdA==",
            "future_v3_key": {"hello": 1},
            "store_items": {"blizzard": {}, "ch5": {}},
            "blizzard_gashapon": {},
            "gasha_specs": {
                "blizzard": {
                    # 合法双维（per_stat_gain）
                    "30390": {
                        "name": "以寒淬骨+",
                        "short": "体意+105/上限-20",
                        "tier_color": "gold",
                        "orig_price": 100,
                        "upgrade_tier": 0,
                        "stats": [104, 106],
                        "per_stat_gain": 105,
                        "ps_cap_delta": -20,
                        "ppa_bucket": 3,
                        "provisional": False,
                    },
                    # 合法全六维（不引入 all_6）
                    "30391": {
                        "name": "全维冬训",
                        "short": "全维+20",
                        "tier_color": "purple",
                        "orig_price": 80,
                        "stats": [101, 102, 103, 104, 105, 106],
                        "per_stat_gain": 20,
                        "ppa_bucket": 2,
                    },
                    # 非法：严禁旧歧义键名 gain
                    "30380": {"name": "非法旧gain", "stats": [104, 106], "gain": 105},
                    # 非法：rec_one_stat 与 rec_two_stats 互斥
                    "30381": {"name": "互斥推荐", "rec_one_stat": True, "rec_two_stats": True, "per_stat_gain": 30},
                    # 非法：drain_all_ps 与 no_drain_ps 互斥
                    "30382": {"name": "互斥耗体", "drain_all_ps": True, "no_drain_ps": True},
                    # 非法：stat 与 stats 同时指定
                    "30383": {"name": "互斥维度", "stat": 101, "stats": [104, 106], "per_stat_gain": 30},
                    # 非法：gain_min > gain_max
                    "30384": {"name": "非法区间", "rec_one_stat": True, "gain_min": 90, "gain_max": 20},
                },
                "ch5": {},
            },
            "event_choices": {
                "9101234": {
                    "name": "林原存钱心愿",
                    "branches": {
                        "1": {"ps": 20, "coins": 50, "props": {"101": 15}, "max_props": {"101": 20}, "label": "稳妥存钱"},
                        "2": {"ps": -10, "coins": 120, "label": "全力攒金"},
                    },
                },
                # 非法分支键 99 仅跳过单条
                "9109999": {"name": "坏事件", "branches": {"99": {"ps": 10}}},
            },
            "wish_tasks": {
                "113": {
                    "char_id": 1030,
                    "name": "存钱大作战",
                    "kind": "gold_hold",
                    "target": 500,
                    "stat_id": 0,
                    "reward_ev": 120,
                    "reward_mode": "free_shop",
                    "short": "存满500金",
                },
                # 非法 kind 仅跳过单条
                "999": {"kind": "evil_kind", "target": 100},
            },
            "wish_guides": {
                "1020": {
                    "wish_name": "标签配方",
                    "headline": "优先凑齐3速+2技标签触发大成功",
                    "short": "3速+2技",
                    "trigger_views": ["WishRecipeView"],
                },
                # 缺 headline 仅跳过单条
                "1021": {"wish_name": "缺标题"},
            },
            "verified_overrides": {
                "gasha_specs": {
                    "blizzard": {
                        "30001": {
                            "max_client_version": "0.36.9",
                            "name": "勘误覆盖测试",
                            "short": "投射+99",
                            "stat": 101,
                            "per_stat_gain": 99,
                            "orig_price": 80,
                            "ppa_bucket": 2,
                        },
                        # 缺 max_client_version 跳过
                        "30002": {"name": "缺版本", "stat": 101, "per_stat_gain": 50},
                    }
                }
            },
        })

        sanitized, stats = cd.validate_and_sanitize_overlay(raw_ov)
        self.assertIsNotNone(sanitized)
        self.assertTrue(stats["ok"])
        self.assertEqual(stats["accepted_gasha_specs_blizzard"], 2)
        self.assertEqual(stats["accepted_event_choices"], 1)
        self.assertEqual(stats["accepted_wish_tasks"], 1)
        self.assertEqual(stats["accepted_wish_guides"], 1)
        self.assertEqual(stats["accepted_verified_overrides"], 1)
        self.assertEqual(stats["skipped_items"], 9)
        self.assertEqual(sanitized["sig"], "ed25519:dGVzdA==")  # type: ignore[index]
        self.assertNotIn("future_v3_key", sanitized)  # type: ignore[operator]

        # 加载进内存并测试统一 Data Pack 读接口与版本门禁
        self._load_overlay_into_cache(raw_ov)
        self.assertEqual(cd.lookup_overlay_event_choice(9101234)["branches"]["1"]["coins"], 50)  # type: ignore[index]
        self.assertEqual(cd.lookup_overlay_wish_task(113)["target"], 500)  # type: ignore[index]
        self.assertEqual(cd.get_overlay_wish_tasks_map()[113]["kind"], "gold_hold")
        self.assertIn("3速+2技", cd.lookup_overlay_wish_guide(1020)["headline"])  # type: ignore[index]
        self.assertIn(1020, cd.get_overlay_wish_guides_map())

        # verified_overrides 版本门禁：<= 0.36.9 生效，0.37.0 失效
        vo_hit = cd.lookup_verified_override("gasha_specs", 30001, "blizzard", app_version="0.36.0")
        self.assertIsNotNone(vo_hit)
        self.assertEqual(vo_hit["per_stat_gain"], 99)  # type: ignore[index]
        self.assertIsNone(cd.lookup_verified_override("gasha_specs", 30001, "blizzard", app_version="0.37.0"))

        # 旧版 v1 overlay（无新顶层键）仍 100% 零破坏通过
        legacy_ov = _sign_overlay({
            "schema": 1,
            "dict_version": "2026-12-28.1",
            "ingest_enabled": True,
            "min_client_version": "0.32.0",
            "published_at": "",
            "notes": "legacy",
            "store_items": {"blizzard": {}, "ch5": {}},
            "blizzard_gashapon": {},
        })
        san_leg, st_leg = cd.validate_and_sanitize_overlay(legacy_ov)
        self.assertIsNotNone(san_leg)
        self.assertTrue(st_leg["ok"])
        self.assertEqual(san_leg["gasha_specs"], {"blizzard": {}, "ch5": {}})  # type: ignore[index]
        self.assertEqual(san_leg["sig"], "")  # type: ignore[index]

    def test_gasha_specs_per_stat_gain_no_halving_and_exact_vs_fallback(self) -> None:
        from ev import gacha as ev_gacha
        from ev import primitives as ev_prim
        import gacha_visual_parser as gvp

        self._load_overlay_into_cache({
            "schema": 1,
            "dict_version": "2027-01-02.2",
            "ingest_enabled": True,
            "min_client_version": "0.34.0",
            "published_at": "",
            "notes": "gasha_specs consumption",
            "sig": "",
            "store_items": {"blizzard": {}, "ch5": {}},
            "blizzard_gashapon": {},
            "gasha_specs": {
                "blizzard": {
                    # 静态已知 30001 必须被普通 gasha_specs 硬锁拒绝
                    "30001": {"name": "企图覆盖静态", "stat": 101, "per_stat_gain": 250, "orig_price": 80},
                    # 双维 per_stat_gain=105（绝不能腰斩成 52）
                    "30390": {
                        "name": "以寒淬骨+",
                        "short": "体意+105",
                        "tier_color": "gold",
                        "orig_price": 100,
                        "stats": [104, 106],
                        "per_stat_gain": 105,
                        "ppa_bucket": 3,
                    },
                    # 全六维 per_stat_gain=20（绝不能腰斩成 3）
                    "30391": {
                        "name": "极地全训",
                        "short": "全维+20",
                        "tier_color": "purple",
                        "orig_price": 80,
                        "stats": [101, 102, 103, 104, 105, 106],
                        "per_stat_gain": 20,
                        "ppa_bucket": 2,
                    },
                    # 双推荐 per_stat_gain=48（绝不能腰斩成 24）
                    "30392": {
                        "name": "双推测试",
                        "short": "双推+48",
                        "tier_color": "purple",
                        "orig_price": 80,
                        "rec_two_stats": True,
                        "per_stat_gain": 48,
                        "ppa_bucket": 2,
                    },
                    # 单推荐随机区间（省略 per_stat_gain，依赖 gain_min/gain_max）
                    "30393": {
                        "name": "冰湖冬钓+",
                        "short": "随机1推+24~96",
                        "tier_color": "purple",
                        "orig_price": 80,
                        "rec_one_stat": True,
                        "gain_min": 24,
                        "gain_max": 96,
                        "ppa_bucket": 2,
                    },
                    # 0 阶母条目 + 精确 1 阶条目（精确 1 阶 80 不得被乘 1.25 变成 100）
                    "30394": {
                        "name": "测试单维",
                        "short": "投射+60",
                        "tier_color": "purple",
                        "orig_price": 80,
                        "upgrade_tier": 0,
                        "stat": 101,
                        "per_stat_gain": 60,
                        "ppa_bucket": 2,
                    },
                    "30395": {
                        "name": "测试单维·增",
                        "short": "投射+80",
                        "tier_color": "purple",
                        "orig_price": 80,
                        "upgrade_tier": 1,
                        "stat": 101,
                        "per_stat_gain": 80,
                        "ppa_bucket": 2,
                    },
                    # 过渡展示卡（provisional=True：显示名称但不编造估值）
                    "30397": {
                        "name": "极寒苦行",
                        "short": "极寒苦行(待测)",
                        "tier_color": "gold",
                        "orig_price": 100,
                        "provisional": True,
                    },
                    # 即时金币 + 必定成功测试
                    "30398": {
                        "name": "金库奇蛋",
                        "short": "立得+180金",
                        "orig_price": 100,
                        "instant_gold": 180,
                        "sure_success_days": 3,
                    },
                },
                "ch5": {},
            },
            "event_choices": {},
            "wish_tasks": {},
            "wish_guides": {},
            "verified_overrides": {},
        })

        # 1) 硬锁：普通 gasha_specs 不得覆写静态 30001
        self.assertIsNone(cd.lookup_overlay_gasha_spec(30001, "blizzard"))

        # 构造雪原零 PPA、1.0 均权测试局面（R35 避开前 3 周早盘折现）
        state = _make_clean_state(
            chapter_cfg_id=7,
            round=35,
            exp_round=35,
            gasha_ppa={1: 0, 2: 0, 3: 0, 4: 0},
            main_char_id=1001,
            props={101: 400, 102: 400, 103: 400, 104: 400, 105: 400, 106: 400},
            prop_max={101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
        )
        strat = {"weights": {"stat_base_value": {str(k): 1.0 for k in range(101, 107)}}}

        # 以 calc_stat_gain_ev(101, 1) 计算当前局面下 1 点单维属性的精确 EV 基准（props=400 < 1200 为 2.0 EV/点）
        unit_ev, _ = ev_prim.calc_stat_gain_ev(
            101, 100.0, state["props"], state["prop_max"], strat, round_num=35, apply_1200_discount=True, rem_trains=5
        )
        ev_per_pt = unit_ev / 100.0

        # 2) 双维 per_stat_gain=105 -> 转译 gain=210，EV 应精确等于 210 * ev_per_pt（绝不腰斩成 105 * ev_per_pt！）
        spec_30390 = cd.lookup_overlay_gasha_spec(30390, "blizzard")
        self.assertIsNotNone(spec_30390)
        ovr_30390 = ev_prim.translate_gasha_spec_to_override(spec_30390, 30390)  # type: ignore[arg-type]
        self.assertEqual(ovr_30390["gain"], 210)
        ev_2d, tag_2d, _ = ev_gacha.calc_gashapon_dynamic_ev(30390, 100, 0, state, strategy=strat)
        self.assertAlmostEqual(ev_2d, 210.0 * ev_per_pt, delta=3.0)
        self.assertIn("体意+105", tag_2d)

        # 3) 全六维 per_stat_gain=20 -> 转译 gain=120，EV 应精确等于 120 * ev_per_pt（绝不腰斩成 20 * ev_per_pt！）
        spec_30391 = cd.lookup_overlay_gasha_spec(30391, "blizzard")
        ovr_30391 = ev_prim.translate_gasha_spec_to_override(spec_30391, 30391)  # type: ignore[arg-type]
        self.assertEqual(ovr_30391["gain"], 120)
        ev_6d, _, _ = ev_gacha.calc_gashapon_dynamic_ev(30391, 80, 0, state, strategy=strat)
        self.assertAlmostEqual(ev_6d, 120.0 * ev_per_pt, delta=3.0)

        # 4) 双推荐 per_stat_gain=48 -> 转译 gain=96，EV 应精确等于 96 * ev_per_pt（绝不腰斩成 48 * ev_per_pt！）
        ev_r2, tag_r2, _ = ev_gacha.calc_gashapon_dynamic_ev(30392, 80, 0, state, strategy=strat)
        self.assertAlmostEqual(ev_r2, 96.0 * ev_per_pt, delta=3.0)
        self.assertIn("双推+48", tag_r2)

        # 5) 随机单推荐区间 +24~96 -> 期望均值 60，EV 应精确等于 60 * ev_per_pt
        ev_r1, tag_r1, _ = ev_gacha.calc_gashapon_dynamic_ev(30393, 80, 0, state, strategy=strat)
        self.assertAlmostEqual(ev_r1, 60.0 * ev_per_pt, delta=3.0)
        self.assertIn("随机1推+24~96", tag_r1)

        # 6) 精确 1 阶 30395 (per_stat_gain=80) 不得被二次乘 1.25（=80*ev_per_pt，绝不是 100*ev_per_pt）；
        #    回退 1 阶 30396 (母 30394=60) 应乘 1.25 -> 75 * ev_per_pt 且短标带 ≈
        ev_exact_t1, tag_exact_t1, _ = ev_gacha.calc_gashapon_dynamic_ev(30395, 80, 0, state, strategy=strat)
        self.assertAlmostEqual(ev_exact_t1, 80.0 * ev_per_pt, delta=3.0)
        self.assertIn("✨增强·", tag_exact_t1)

        ev_fb_t1, tag_fb_t1, _ = ev_gacha.calc_gashapon_dynamic_ev(
            30396, 80, 0, state, strategy=strat, visual_override={"trans_id_list": [30394, 30396]}
        )
        self.assertAlmostEqual(ev_fb_t1, 75.0 * ev_per_pt, delta=3.0)
        self.assertIn("≈", tag_fb_t1)

        # 7) provisional=True 仅展示准确短名，估值严格等于普通未收录安全网
        ev_prov, tag_prov, _ = ev_gacha.calc_gashapon_dynamic_ev(30397, 100, 0, state, strategy=strat)
        ev_unk, _, _ = ev_gacha.calc_gashapon_dynamic_ev(30399, 100, 0, state, strategy=strat)
        self.assertEqual(ev_prov, ev_unk)
        self.assertEqual(tag_prov, "极寒苦行(待测)")

        # 8) instant_gold 消费
        self.assertEqual(ev_gacha.calc_gasha_instant_gold(30398, state, strat), 180)

        # 9) gacha_visual_parser 对非 provisional spec 跳过重复 OCR，对 provisional 仍保持待识别
        state_slots = dict(state, gashapon_list=[
            {"idx": 1, "cfg_id": 30390, "price": 100, "mates": 0},
            {"idx": 2, "cfg_id": 30397, "price": 100, "mates": 0},
        ])
        unk_slots = gvp.get_blizzard_unknown_gacha_slots(state_slots)
        self.assertEqual([u["cfg_id"] for u in unk_slots], [30397])

    def test_v2_observe_kinds_and_card_desc_anti_chat_guard(self) -> None:
        # 1) 合法 gasha_card 通过校验
        ok_card, reason_card = cd._sanitize_and_validate_observe_item({
            "obs_key": "gasha:blizzard:30390",
            "obs_kind": "gasha_card",
            "chapter_family": "blizzard",
            "clean_grade": "silver",
            "conflict_local": 0,
            "payload": {
                "cfg_id": 30390,
                "round": 18,
                "price": 100,
                "price_clean": True,
                "tier_color": "gold",
                "card_title": "以寒淬骨+",
                "card_desc": "体能和意识属性提升105，精力上限消耗20",
                "stats": [104, 106],
                "per_stat_gain": 105,
                "ps_cap_delta": -20,
                "confidence": 0.96,
            },
        })
        self.assertIsNotNone(ok_card, f"合法 gasha_card 被误拒: {reason_card}")

        # 2) 聊天弹窗文本（含游戏锚点词但有说话人冒号 / 时间戳 / @提及 / 邮箱 / URL / 锚点不足）全部拦截
        bad_descs = [
            "小明：精力不够了，推荐换体能训练",
            "Alice: 属性提升太慢了，推荐训练",
            "14:32 精力恢复了，推荐属性训练",
            "@群友 体能属性提升推荐",
            "精力恢复很快，详情看 https://example.com",
            "测试邮箱 test@example.com 精力属性提升",
            "今天天气不错",  # 锚点不足
        ]
        for bad_d in bad_descs:
            self.assertFalse(cd.is_safe_card_desc(bad_d), f"恶意/聊天文本未被拦: {bad_d!r}")

        # 3) 纯数字 event_branch_diff 与 wish_task_obs 通过白名单
        ok_ev, reason_ev = cd._sanitize_and_validate_observe_item({
            "obs_key": "event:blizzard:9101234_1",
            "obs_kind": "event_branch_diff",
            "chapter_family": "blizzard",
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": {
                "round": 22,
                "main_char_id": 1041,
                "event_id": 9101234,
                "branch_idx": 1,
                "ps_delta": 15,
                "gold_delta": 50,
                "prop_deltas": {"101": 12},
                "prop_max_deltas": {"101": 20},
                "states_added": [370],
                "atomic_clean": True,
            },
        })
        self.assertIsNotNone(ok_ev, f"合法 event_branch_diff 被误拒: {reason_ev}")

        ok_wt, reason_wt = cd._sanitize_and_validate_observe_item({
            "obs_key": "wish:blizzard:113",
            "obs_kind": "wish_task_obs",
            "chapter_family": "blizzard",
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": {
                "round": 25,
                "main_char_id": 1030,
                "task_cfg_id": 113,
                "obs_phase": "completed",
                "progress_before": 480,
                "progress_after": 520,
                "left_round": 6,
                "inferred_kind": "gold_hold",
                "inferred_stat_id": 0,
                "reward_ps_delta": 20,
                "reward_gold_delta": 0,
                "reward_prop_deltas": {"106": 40},
                "reward_prop_max_deltas": {},
                "reward_states_added": [],
            },
        })
        self.assertIsNotNone(ok_wt, f"合法 wish_task_obs 被误拒: {reason_wt}")

        # 4) 非法 wish_task_obs 枚举与 stat_id 拒收
        bad_wt, _ = cd._sanitize_and_validate_observe_item({
            "obs_key": "wish:blizzard:113",
            "obs_kind": "wish_task_obs",
            "chapter_family": "blizzard",
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": {
                "task_cfg_id": 113,
                "obs_phase": "hacked",
            },
        })
        self.assertIsNone(bad_wt)

    def test_knife2_store_id_guard_gasha_card_and_silver_max_ps_delta(self) -> None:
        """刀 2：商店异常小 ID/大 ID 区间守卫、gasha_card 四重硬闸与紫泡剥离、silver 档 max_ps_delta 推导与纯数字事件/心愿采集。"""
        obs = cd.CrowdDictObserver()
        cfg_on = {
            "crowd_dict_enabled": True,
            "crowd_dict_install_salt": "abcd1234abcd1234",
        }
        st = _make_clean_state()

        # 1) 商店异常小 ID (1/2/3/5/9/41) 与异常大 ID (104101..104107) 在 shelf/buy_diff/store_ocr 全部静默拦截
        for bad_iid in (1, 2, 3, 5, 9, 41, 104101, 104107):
            self.assertFalse(cd.is_valid_store_item_id_for_crowd(bad_iid, "blizzard"))
            cd.append_crowd_event(st, {"type": "store_shelf", "item_id": bad_iid, "price": 50})
            cd.append_crowd_event(st, {
                "type": "store_buy_diff",
                "item_id": bad_iid,
                "atomic_clean": True,
                "props_before": {101: 400},
                "props_after": {101: 430},
                "prop_max_after": {101: 1600},
            })
            cd.append_crowd_event(st, {
                "type": "store_ocr",
                "item_id": bad_iid,
                "name": "异常串场道具",
                "cat": "stat",
                "mode": "single",
                "gain": 30,
                "confidence": 0.95,
            })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 0)
        self.assertTrue(cd.is_valid_store_item_id_for_crowd(31299, "blizzard"))
        self.assertTrue(cd.is_valid_store_item_id_for_crowd(400105, "blizzard"))
        self.assertTrue(cd.is_valid_store_item_id_for_crowd(1005, "ch5"))
        self.assertFalse(cd.is_valid_store_item_id_for_crowd(41, "ch5"))

        # 2) gasha_card 四重硬闸：缺 foreground_verified 丢弃；带雪原紫泡文本防御性剥离后干净入队
        cd.append_crowd_event(st, {
            "type": "gasha_card",
            "cfg_id": 30308,
            "price": 100,
            "tier_color": "gold",
            "card_title": "以寒淬骨+",
            "card_desc": "体能、意识各+105 [+63]，本局精力上限-20",
            "foreground_verified": False,
        })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 0)

        cd.append_crowd_event(st, {
            "type": "gasha_card",
            "cfg_id": 30308,
            "price": 100,
            "trans_id_list": [30308, 30320, 30332],
            "tier_color": "gold",
            "card_title": "以寒淬骨+",
            "card_desc": "体能、意识各+105\n[十63]，本局精力上限-20",
            "confidence": 0.92,
            "foreground_verified": True,
            "ui_anchor_verified": True,
            "price_aligned": True,
            "inferred_spec": {"stats": [104, 106], "per_stat_gain": 105, "ps_cap_delta": -20},
        })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 1)
        gc_it = obs.peek_queue()[-1]
        self.assertEqual(gc_it["obs_kind"], "gasha_card")
        self.assertEqual(gc_it["payload"]["card_desc"], "体能、意识各+105，本局精力上限-20")
        self.assertEqual(gc_it["payload"]["per_stat_gain"], 105)
        self.assertEqual(gc_it["payload"]["stats"], [104, 106])
        self.assertEqual(gc_it["payload"]["ps_cap_delta"], -20)
        self.assertNotIn("gain", gc_it["payload"])

        # 3) gasha_diff (silver)：直接传 max_ps_delta vs ps_max_confirmed=False 不误采
        cd.append_crowd_event(st, {
            "type": "gasha_buy_diff",
            "cfg_id": 30308,
            "atomic_clean": True,
            "mates": 1,
            "price": 100,
            "trans_id_list": [30308, 30320, 30332],
            "max_ps_delta": -20,
            "ps_max_confirmed": True,
            "props_before": {104: 400, 106: 400, 101: 400},
            "props_after": {104: 505, 106: 505, 101: 415},
            "prop_max_after": {104: 1600, 106: 1600, 101: 1600},
        })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 1)
        sv_it = obs.peek_queue()[-1]
        self.assertEqual(sv_it["obs_kind"], "gasha_diff")
        self.assertEqual(sv_it["clean_grade"], "silver")
        self.assertEqual(sv_it["payload"]["max_ps_delta"], -20)
        self.assertIs(sv_it["payload"]["clean_stat"], False)
        self.assertNotIn("base_lo", sv_it["payload"])

        # ps_max_confirmed=False 时不得推导 max_ps_delta
        cd.append_crowd_event(st, {
            "type": "gasha_buy_diff",
            "cfg_id": 30320,
            "atomic_clean": True,
            "mates": 1,
            "price": 100,
            "ps_max_confirmed": False,
            "ps_cap_before": 130,
            "ps_cap_after": 110,
            "states_added": [99001],
        })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 1)
        sv_unconf = obs.peek_queue()[-1]
        self.assertNotIn("max_ps_delta", sv_unconf["payload"])
        self.assertEqual(sv_unconf["payload"]["states_added"], [99001])

        # 4) 纯数字 event_branch_diff 与 wish_task_obs 旁路采集事件可正常入队通过白名单
        cd.append_crowd_event(st, {
            "type": "event_branch_diff",
            "event_id": 910888,
            "branch_idx": 2,
            "main_char_id": 1041,
            "ps_delta": 20,
            "gold_delta": 40,
            "prop_deltas": {104: 15},
            "atomic_clean": True,
        })
        cd.append_crowd_event(st, {
            "type": "wish_task_obs",
            "task_cfg_id": 189,
            "obs_phase": "completed",
            "main_char_id": 1030,
            "progress_before": 450,
            "progress_after": 500,
            "inferred_kind": "gold_hold",
            "reward_ps_delta": 15,
        })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 2)
        kinds_tail = [x["obs_kind"] for x in obs.peek_queue()[-2:]]
        self.assertEqual(kinds_tail, ["event_branch_diff", "wish_task_obs"])

        # 5) 静态 event_choices.json 已收录的 (event_id=40, branch_idx=1) 必须被硬锁跳过；
        #    gasha_card 缺省 ui_anchor_verified / price_aligned 必须 fail-closed 拒收
        cd.append_crowd_event(st, {
            "type": "event_branch_diff",
            "event_id": 40,
            "branch_idx": 1,
            "ps_delta": 10,
            "atomic_clean": True,
        })
        cd.append_crowd_event(st, {
            "type": "gasha_card",
            "cfg_id": 30308,
            "price": 100,
            "tier_color": "gold",
            "card_title": "以寒淬骨+",
            "card_desc": "体能、意识各+105，本局精力上限-20",
            "foreground_verified": True,
        })
        self.assertEqual(obs.drain_state_events(st, hud_config=cfg_on), 0)

    def test_skill_overrides_overlay_and_skill_choice_rebellion_radar(self):
        """云端 Data Pack `skill_overrides` 热更桶 + 选技叛逆率雷达全链路（状态机 -> HUD -> crowd_dict -> 巡检格式化）。"""
        import edu_state_machine as sm
        import skill_advisor as sa
        from hud_controller_base import HUDControllerBase

        # 1) skill_overrides 校验、SHA-256 与只读查询（坏条目单条跳过不炸整包）
        raw_ov = {
            "schema": 1,
            "dict_version": "2027-01-02.9",
            "ingest_enabled": True,
            "min_client_version": "0.37.0",
            "published_at": "2027-01-02T15:00:00Z",
            "notes": "skill overrides test",
            "sig": "",
            "store_items": {"blizzard": {}, "ch5": {}},
            "blizzard_gashapon": {},
            "gasha_specs": {"blizzard": {}, "ch5": {}},
            "event_choices": {},
            "wish_tasks": {},
            "wish_guides": {},
            "skill_overrides": {
                "210028": {
                    "card_style": "速度",
                    "disable_mismatch": True,
                    "action_attr_weights": {"防守": 70, "运控": 30},
                    "notes": "实机复核热修",
                },
                "299992": {
                    "name": "冰原抢断",
                    "rarity": "蓝",
                    "quality": 1,
                    "role_tag": "通用",
                    "is_action_card": True,
                    "card_style": "力量",
                },
                "bad_id": {"name": "非法键"},
                "299993": {"name": "含隐私 /home/alice/x"},
            },
            "verified_overrides": {},
        }
        raw_ov["sha256"] = cd.compute_overlay_sha256(raw_ov)
        sanitized, stats = cd.validate_and_sanitize_overlay(raw_ov)
        self.assertIsNotNone(sanitized)
        self.assertEqual(stats["accepted_skill_overrides"], 2)
        self.assertEqual(stats["skipped_items"], 2)

        self._load_overlay_into_cache(raw_ov)
        p28 = cd.lookup_overlay_skill_override(210028)
        self.assertIsNotNone(p28)
        self.assertTrue(p28["disable_mismatch"])
        self.assertEqual(p28["action_attr_weights"], {"防守": 70, "运控": 30})
        all_sk = cd.get_overlay_skill_overrides_map()
        self.assertIn(299992, all_sk)
        self.assertEqual(cd.get_overlay_status()["skill_overrides_count"], 2)

        # 2) 状态机 cs_edu_choice_skill -> HUDControllerBase.flush_pending_skill_pick_to_crowd -> CrowdDictObserver
        #    选用未打 disable_mismatch 补丁的【速】防卡 210046 急速盯防验证 mismatch 逆选上报
        st = sm.make_initial_state()
        st["main_char_id"] = 1046
        st["round"] = 18
        st["chapter_cfg_id"] = 7
        sm.update_ui_state_from_line(
            st,
            "[EDU_MODEL]_SwitchState 进入状态: 22 { skill_list = { { skill_id = 210418, note_id = 0, skill_lib_type = 0 }, { skill_id = 210046, note_id = 0, skill_lib_type = 0 }, { skill_id = 210288, note_id = 0, skill_lib_type = 0 } } }",
        )
        evals = sa.evaluate_skill_choices(1046, list(st["cur_skill_choices"]), skill_mode="combat")

        class _StubHUD(HUDControllerBase):
            def __init__(self):
                self.hud_config = {"skill_mode": "combat", "crowd_dict_enabled": True}
                self._last_skill_evals = list(evals)
                self._last_skill_eval_char_id = 1046

        hud = _StubHUD()
        # 玩家无视 HUD 对 210046 的 mismatch 警示，强行选择了 210046
        sm.update_ui_state_from_line(st, "request_call: education.cs_edu_choice_skill { skill_id = 210046 }")
        self.assertIn("_pending_skill_pick", st)
        hud.flush_pending_skill_pick_to_crowd(st)
        self.assertNotIn("_pending_skill_pick", st)

        obs = cd.CrowdDictObserver()
        cfg_on = {"crowd_dict_enabled": True, "crowd_dict_install_salt": "a" * 32}
        enq = obs.drain_state_events(st, hud_config=cfg_on)
        self.assertEqual(enq, 1)
        item = obs.peek_queue()[-1]
        self.assertEqual(item["obs_kind"], "skill_choice")
        self.assertEqual(item["obs_key"], "skill:combat:1046_210046")
        self.assertEqual(item["conflict_local"], 1)
        self.assertEqual(item["payload"]["main_char_id"], 1046)
        self.assertEqual(item["payload"]["picked_skill_id"], 210046)
        self.assertEqual(item["payload"]["picked_style_key"], "mismatch")
        self.assertTrue(item["payload"]["is_override"])
        self.assertIn(210046, item["payload"]["cand_mismatch_ids"])
        self.assertEqual(set(item["payload"]["cand_skill_ids"]), {210418, 210046, 210288})

        # 3) 巡检脚本格式化校验（私有管理员脚本不随公开仓导出，公开导出仓跳过此段）
        scripts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if os.path.isfile(os.path.join(scripts_dir, "check_skill_radar.py")):
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            import check_skill_radar as csr

            rep = csr.format_radar_report(
                {
                    "days": 14,
                    "since_day": "2026-12-20",
                    "mode": "combat",
                    "min_shown": 3,
                    "total_groups": 1,
                    "anomaly_count": 1,
                    "items": [
                        {
                            "char_id": 1046,
                            "skill_id": 210028,
                            "skill_mode": "combat",
                            "style_key": "mismatch",
                            "shown_cnt": 10,
                            "picked_cnt": 6,
                            "override_picked_cnt": 6,
                            "pick_rate": 0.6,
                            "override_rate": 0.6,
                            "anomaly_level": "high",
                            "latest_day": "2027-01-02",
                        }
                    ],
                },
                {1046: "希雅"},
                {210028: {"name": "快速盯防", "rarity": "蓝", "card_style": "速度"}},
            )
            self.assertIn("希雅(1046)", rep)
            self.assertIn("快速盯防(210028", rep)
            self.assertIn("高危误判嫌疑", rep)
            self.assertIn("skill_overrides", rep)


if __name__ == "__main__":
    unittest.main()
