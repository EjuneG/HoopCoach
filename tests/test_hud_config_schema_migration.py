#!/usr/bin/env python3
"""
HUD 配置模板对齐、运行期忽略保护与自动 Schema 迁移回归测试：
1. config/hud_config.example.json 与 get_default_hud_config() 结构严格一致（防止模板漂移）；
2. 首次运行缺失 config/hud_config.json 时，create_if_missing=True 自动生成标准配置文件；
3. 旧结构/缺字段/含废弃键的 hud_config.json 在 load_hud_config() 时自动原地升级并保留用户个人值；
4. 注册跨版本 HUD_CONFIG_MIGRATIONS 时，能按 schema_version 顺序执行字段重命名等结构重构并写盘；
5. 损坏 JSON 文件在 auto_migrate=True 时绝不被静默覆写；
6. config/hud_config.json 与 config/launcher_ui.json 均在热更新保护名单内。
"""

import json
import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import bootstrap
import coach_catalogs as cc
import live_coach as lc
import storage_io
import updater


class TestHudConfigSchemaMigration(unittest.TestCase):
    def test_example_template_matches_default_schema(self) -> None:
        """config/hud_config.example.json 必须与 get_default_hud_config() 的键结构完全一致。"""
        tpl_path = os.path.join(ROOT_DIR, "config", "hud_config.example.json")
        self.assertTrue(os.path.isfile(tpl_path), "缺少 config/hud_config.example.json 模板文件")
        with open(tpl_path, "r", encoding="utf-8") as f:
            tpl = json.load(f)

        default_cfg = cc.get_default_hud_config()
        self.assertEqual(set(tpl.keys()), set(default_cfg.keys()))
        self.assertEqual(tpl["schema_version"], cc.HUD_CONFIG_SCHEMA_VERSION)
        self.assertEqual(
            set(tpl["recommendations"].keys()),
            set(default_cfg["recommendations"].keys()),
        )
        self.assertEqual(set(tpl["focus"].keys()), set(default_cfg["focus"].keys()))

    def test_create_if_missing_bootstraps_config_file(self) -> None:
        """缺失 hud_config.json 时，ensure_hud_config_synced() 自动从模板创建文件。"""
        with tempfile.TemporaryDirectory(prefix="hoopcoach_cfg_init_") as tmp:
            cfg_path = os.path.join(tmp, "hud_config.json")
            orig_file = lc.HUD_CONFIG_FILE
            try:
                lc.HUD_CONFIG_FILE = cfg_path
                storage_io.invalidate_hud_config_cache(cfg_path)

                # 默认 load_hud_config(create_if_missing=False) 不主动建文件
                cfg_ro = lc.load_hud_config()
                self.assertEqual(cfg_ro["schema_version"], cc.HUD_CONFIG_SCHEMA_VERSION)
                self.assertFalse(os.path.exists(cfg_path))

                # ensure_hud_config_synced() 主动落盘
                cfg_synced = lc.ensure_hud_config_synced()
                self.assertTrue(os.path.isfile(cfg_path))
                with open(cfg_path, "r", encoding="utf-8") as f:
                    disk_cfg = json.load(f)
                self.assertEqual(disk_cfg, cfg_synced)
                self.assertEqual(disk_cfg["schema_version"], cc.HUD_CONFIG_SCHEMA_VERSION)
            finally:
                lc.HUD_CONFIG_FILE = orig_file
                storage_io.invalidate_hud_config_cache(cfg_path)

    def test_auto_migrate_adds_new_keys_and_preserves_user_values(self) -> None:
        """旧结构配置（缺新键、无 schema_version、含废弃键）读取时自动更新磁盘且保留用户偏好。"""
        with tempfile.TemporaryDirectory(prefix="hoopcoach_cfg_mig_") as tmp:
            cfg_path = os.path.join(tmp, "hud_config.json")
            legacy_cfg = {
                "diegetic_mode": False,
                "skill_mode": "combat",
                "strategy_name": "gacha_flow",
                "last_seen_changelog_version": "v0.22.4",
                "obsolete_legacy_flag": True,
                "recommendations": {
                    "train": False,
                    "shop": True,
                },
                "focus": {
                    "stat": 102,
                    "bonus": 1.2,
                },
            }
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(legacy_cfg, f, ensure_ascii=False, indent=2)

            orig_file = lc.HUD_CONFIG_FILE
            try:
                lc.HUD_CONFIG_FILE = cfg_path
                storage_io.invalidate_hud_config_cache(cfg_path)

                loaded = lc.load_hud_config()
                with open(cfg_path, "r", encoding="utf-8") as f:
                    disk_after = json.load(f)

                # 已自动原子写回最新结构
                self.assertEqual(disk_after, loaded)
                self.assertEqual(disk_after["schema_version"], cc.HUD_CONFIG_SCHEMA_VERSION)
                # 补齐了所有新增默认键
                self.assertEqual(disk_after["note_scan_min_rank"], 6)
                self.assertIs(disk_after["minimize_to_tray"], True)
                self.assertEqual(disk_after["hud_positions"], {})
                # 清理了废弃键
                self.assertNotIn("obsolete_legacy_flag", disk_after)
                # 完整保留用户个人设置
                self.assertIs(disk_after["diegetic_mode"], False)
                self.assertEqual(disk_after["skill_mode"], "combat")
                self.assertEqual(disk_after["strategy_name"], "gacha_flow")
                self.assertEqual(disk_after["last_seen_changelog_version"], "v0.22.4")
                self.assertIs(disk_after["recommendations"]["train"], False)
                self.assertIs(disk_after["recommendations"]["story"], True)
                self.assertEqual(disk_after["focus"]["stat"], 102)
            finally:
                lc.HUD_CONFIG_FILE = orig_file
                storage_io.invalidate_hud_config_cache(cfg_path)

    def test_custom_versioned_migration_step_rewrites_renamed_field(self) -> None:
        """注册跨版本迁移函数后，能把旧键的值迁移至新键并自动落盘。"""
        with tempfile.TemporaryDirectory(prefix="hoopcoach_cfg_v2_") as tmp:
            cfg_path = os.path.join(tmp, "hud_config.json")
            v1_payload = cc.get_default_hud_config()
            v1_payload["schema_version"] = 1
            v1_payload["legacy_mode_alias"] = "combat"
            v1_payload.pop("skill_mode", None)
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(v1_payload, f, ensure_ascii=False, indent=2)

            orig_file = lc.HUD_CONFIG_FILE
            orig_ver = cc.HUD_CONFIG_SCHEMA_VERSION
            orig_migs = dict(cc.HUD_CONFIG_MIGRATIONS)
            try:
                lc.HUD_CONFIG_FILE = cfg_path
                cc.HUD_CONFIG_SCHEMA_VERSION = 2

                def _migrate_v1_to_v2(d: dict) -> dict:
                    if "legacy_mode_alias" in d and "skill_mode" not in d:
                        d["skill_mode"] = d.pop("legacy_mode_alias")
                    return d

                cc.HUD_CONFIG_MIGRATIONS[1] = _migrate_v1_to_v2
                storage_io.invalidate_hud_config_cache(cfg_path)

                loaded = lc.load_hud_config()
                with open(cfg_path, "r", encoding="utf-8") as f:
                    disk_after = json.load(f)

                self.assertEqual(loaded["schema_version"], 2)
                self.assertEqual(loaded["skill_mode"], "combat")
                self.assertEqual(disk_after["schema_version"], 2)
                self.assertEqual(disk_after["skill_mode"], "combat")
                self.assertNotIn("legacy_mode_alias", disk_after)
            finally:
                cc.HUD_CONFIG_SCHEMA_VERSION = orig_ver
                cc.HUD_CONFIG_MIGRATIONS.clear()
                cc.HUD_CONFIG_MIGRATIONS.update(orig_migs)
                lc.HUD_CONFIG_FILE = orig_file
                storage_io.invalidate_hud_config_cache(cfg_path)

    def test_corrupt_json_is_never_overwritten_by_auto_migrate(self) -> None:
        """损坏的 JSON 文件即使开启 auto_migrate 也绝不被覆盖。"""
        with tempfile.TemporaryDirectory(prefix="hoopcoach_cfg_corrupt_") as tmp:
            cfg_path = os.path.join(tmp, "hud_config.json")
            broken_text = '{"diegetic_mode": true, "broken": '
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write(broken_text)

            orig_file = lc.HUD_CONFIG_FILE
            try:
                lc.HUD_CONFIG_FILE = cfg_path
                storage_io.invalidate_hud_config_cache(cfg_path)

                loaded = lc.load_hud_config(auto_migrate=True, create_if_missing=True)
                self.assertIs(loaded["diegetic_mode"], True)
                with open(cfg_path, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), broken_text)
            finally:
                lc.HUD_CONFIG_FILE = orig_file
                storage_io.invalidate_hud_config_cache(cfg_path)

    def test_runtime_configs_are_protected_in_updater_and_bootstrap(self) -> None:
        """hud_config.json 与 launcher_ui.json 均受热更新保护。"""
        for rel in ("config/hud_config.json", "config/launcher_ui.json"):
            self.assertTrue(updater.is_protected_relpath(rel), f"updater 未保护 {rel}")
            self.assertTrue(bootstrap.is_protected_relpath(rel), f"bootstrap 未保护 {rel}")


if __name__ == "__main__":
    unittest.main()
