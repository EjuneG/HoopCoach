# 自定义育成策略指南（Custom Strategy JSON）

你可以将自己的养成权重放进 `strategies/custom/` 目录，工具会自动扫描并挂入控制台「育成流派」下拉框，且**一键热更新、整包覆盖与异常回滚都会自动保护该目录，不会丢失你的自定义文件**。

---

## 1. 30 秒上手

1. 在桌面控制台「育成流派」右侧点击 **目录**（首次点击会自动创建 `strategies/custom/`）。
2. 复制同目录上层的 `strategies/custom_template.example.json` 到 `strategies/custom/`，重命名为任意名字（例如 `my_jump.json`，**不要以 `_` 或 `.` 开头**）。
3. 只保留你想修改的字段即可，未填写的字段会自动深合并继承 `base` 官方基座。
4. 回到控制台点击 **刷新**，即可在「育成流派」下拉框中选中 `自定义 · <你的策略名>` 实时生效。

### 极简示例（只调想改的参数）

```json
{
  "schema_version": 1,
  "kind": "weights",
  "name": "我的速拉弹跳训练流",
  "short_label": "自·弹跳",
  "base": "training_flow",
  "archetype": "training",
  "description": "略微抬高弹跳与器材彩爆权重，放宽失败率容忍度",
  "weights": {
    "stat_base_value": {
      "102": 1.15,
      "105": 0.95
    },
    "equip_rainbow_realized_delta": 62.0
  },
  "risk_control": {
    "max_acceptable_fail_rate": 18,
    "hard_reject_fail_rate": 38
  }
}
```

---

## 2. 顶层字段说明

| 字段 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `schema_version` | 否 | `1` | Schema 版本号（整数 `>= 1`） |
| `kind` | 否 | `"weights"` | 策略类型，支持 `"weights"`（权重调参）与 `"http_scorer"`（本机 HTTP 评分接口） |
| `name` | 否 | 文件名 | 下拉框展示名（显示为 `自定义 · <name>`） |
| `short_label` | 否 | `自·<前6字>` | 简洁短标签 |
| `base` | 否 | `"training_flow"` | 继承基座：`training_flow` / `store_flow` / `gacha_flow` / `minigame_flow` |
| `archetype` | 否 | 继承 `base` | 流派底盘：`training` / `store` / `gacha` / `minigame` |
| `description` | 否 | `""` | 简短备注 |
| `weights` | 否 | `{}` | 局部覆盖的评分权重（深合并至 `base`） |
| `risk_control` | 否 | `{}` | 局部覆盖的失败率风控阈值 |

---

## 3. 生效权重白名单速查（共 36 项核心权重 + 2 项可选流派倍率 + 2 项风控）

> 历史遗留死键不会生效，写入后控制台会给出温和提示并忽略。

### 3.1 六维与上限（5）
- `stat_base_value`：对象 `{"101": 投射, "102": 弹跳, "103": 防守, "104": 体能, "105": 运控, "106": 意识}`，范围 `0.0～10.0`
- `cap_proximity_decay_start_ratio`：近上限衰减起始比例（默认 `0.92`，范围 `0.5～1.0`）
- `stamina_104_early_decay_ratio`：体能(104) 提前衰减比例（默认 `0.92`，范围 `0.5～1.0`）
- `isolated_106_catchup_extra_mult`：意识(106) 追赶系数（默认 `1.0`，范围 `0.0～5.0`）
- `growth_rate_synergy_scale`：角色成长率联动缩放（默认 `0.0`，范围 `0.0～5.0`）

### 3.2 器材与助教（9）
- `supactor_head_early` / `supactor_head_mid_late`：无熟练度回退人头分（训练流 `19.5` / `11.0`，范围 `0～200`）
- `supactor_gold_bonus` / `supactor_rainbow_bonus`：金圈 / 彩圈额外加分（`0.5` / `2.0`，范围 `0～100`）
- `equip_card_click_rate`：未满器材合训点击率（`0.24`，范围 `0.0～1.0`）
- `equip_rainbow_harvest_prob`：满熟器材彩爆收割概率（`0.13`，范围 `0.0～1.0`）
- `equip_rainbow_realized_delta` / `equip_gold_realized_delta`：彩爆 / 金爆实收增量（`56.0` / `35.0`，范围 `0～500`）
- `equip_option_turn_discount`：器材期权回合折现倍率（`1.0`，范围 `0.0～5.0`）

### 3.3 队友合训（3）
- `teammate_head_bonus`：单队友合训额外人头分（`0.0`，范围 `0～200`）
- `teammate_3plus_synergy_bonus`：3+ 队友同框额外加分（`0.0`，范围 `0～200`）
- `teammate_skill_mult_by_count`：对象 `{"0".."4": float}`，按同框队友数加权（范围 `0.0～20.0`）

### 3.4 经理与老虎机（4）
- `manager_unit_bar_ev`：经理能量单格基准 EV（`28.5`，范围 `0～200`）
- `manager_milestone_scale`：3/6/9 爆里程碑复利缩放（训练 `1.0` / 非训练 `0.65`，范围 `0.0～5.0`）
- `manager_sync_2bar_save_turn_bonus` / `manager_sync_3bar_save_turn_bonus`：同框省回合附加分（`0.0`，范围 `0～200`）

### 3.5 设施升级（5）
- `facility_base_click_rate`：设施基础点击率（`0.167`，范围 `0.0～1.0`）
- `facility_harvest_bonus_mult`：设施升级收割放大倍率（`2.0`，范围 `0.0～10.0`）
- `facility_stamina_opp_cost`：升级设施增量耗体机会成本（`1.05`，范围 `0.0～10.0`）
- `facility_idx6_heal_ev_per_ps`：6 号意识回体每点 EV（`1.15`，范围 `0.0～10.0`）
- `facility_max_lookahead_levels`：设施前瞻升阶层数（整数 `2`，范围 `0～5`）

### 3.6 体力与日程（5）
- `weekday_rest_expected_ps_gain`：平日休息期望回体（`75`，范围 `10～200`）
- `stamina_potential_scale_weekday` / `stamina_potential_scale_weekend`：平日 / 周末体力势能缩放（`1.0`，范围 `0.0～5.0`）
- `weekend_target_ps_offset`：周末目标精力偏移（`0`，范围 `-80～80`）
- `friday_work_ps_floor`：周五保底打工体力线（训练 `0` / 商店 `25` / 扭蛋 `20`，范围 `0～150`）

### 3.7 非训练流、锁训与可选流派倍率（5 + 2）
- `lock_train_penalty_scale`：锁训惩罚缩放（训练 `1.0` / 商店&小游戏 `0.45` / 扭蛋 `0.35`，范围 `0.0～5.0`）
- `store_stat_ev_mult_fallback` / `gasha_stat_ev_mult_fallback`：商店 / 扭蛋流属性兜底倍率（`1.45` / `1.4`，范围 `0.1～5.0`）
- `minigame_flat_add_fallback` / `minigame_pct_mult_fallback`：小游戏流兜底直加 / 乘区（`22.0` / `1.22`）
- `keep_gold_mult`（可选）：覆盖周末留存金币价值倍率（范围 `0.1～5.0`，不填则按 `archetype` 自动走官方口径）
- `gasha_ev_mult`（可选）：覆盖扭蛋全局 EV 倍率（范围 `0.1～5.0`，不填则按 `archetype` 自动走官方口径）

### 3.8 风控 `risk_control`（2）
- `max_acceptable_fail_rate`：可接受失败率上限（默认 `15`，范围 `0～100`）
- `hard_reject_fail_rate`：高危失败率警戒线（默认 `35`，范围 `0～100`，须 `>= max_acceptable_fail_rate`）

---

## 4. 安全与校验机制

- 工具会自动校验 JSON 语法、字段类型（拒绝 `NaN` / `Inf` / 字符串 / 布尔混入数值）与安全上下界，异常文件会被安全跳过并在控制台提示，**不会导致软件崩溃**。
- 删除正在使用的自定义策略文件后，重新启动或刷新列表时会自动平滑回退到默认「训练流」。
- 多端云同步场景下，若另一台设备没有同名自定义策略文件，也会自动平滑回退到「训练流」而不污染配置。

---

## 5. 进阶：接入本机 HTTP 评分服务（`kind: "http_scorer"` · `weekday` v1）

适合社区模型作者或 RL 玩家在不分叉 HoopCoach 的前提下，通过本机回环 HTTP 服务接管**平日七选一（6 训 + 休息）**的 HUD 展示评分。默认完全关闭；非 `http_scorer` 策略不创建后台线程、不发任何请求。

### 5.1 启用方法

1. 复制 `strategies/custom_http_template.example.json` 到 `strategies/custom/` 并重命名（不要以 `_` 或 `.` 开头）。
2. 启动你自己的本机评分服务（监听 `127.0.0.1`），在控制台点击 **刷新** 并选中该策略。
3. 商店、事件、周末、野上平日出行以及服务未启动 / 超时 / 返回 `unsupported` 时，一律自动无缝回落 `base` 官方基座。

```json
{
  "schema_version": 1,
  "kind": "http_scorer",
  "name": "本机雪原 RL 评分",
  "short_label": "外部·RL",
  "base": "store_flow",
  "archetype": "store",
  "description": "连接本机 127.0.0.1 评分服务，异常自动回退官方基座",
  "http_scorer": {
    "endpoint": "http://127.0.0.1:17685/v1/score",
    "timeout_ms": 150,
    "enabled_nodes": ["weekday"],
    "auth_token": ""
  }
}
```

### 5.2 安全与字段约束

- **仅限本机回环**：`endpoint` 必须为 `http://127.0.0.1:...` 或 `http://localhost:...`（拒绝外网地址、`https` 或凭据段）；请求显式绕过系统代理，且只发脱敏状态快照、只收分数用于只读展示，**绝不执行任何游戏操作**。
- **超时与退避**：`timeout_ms` 允许范围 `50～1000`（默认 `150`）；官方 EV 首帧照常绘制，外部结果到达后异步刷新角标，服务未开时按 `2s → 5s → 10s` 自动退避。
- **v1 请求（`POST` UTF-8 JSON）**：仅在平日 7 项齐全且快照变化时触发 1 次，包含 `version=1`、`request_id`（跨局单调不复用）、`node="weekday"`、`chapter_cfg_id`、`exp_round`、`team_ids`、`stars=null`、`enhance_level`（未观测为 `null`）、`equip_ids`（配置 ID，绝不传 64 位 `card_id`）、`props`/`prop_max`（101..106）、`ps`/`ps_max`、`temperature`、`materials`/`building_levels`（21/22/23）、`next_cost=null`、`lamp_bond`（带 `11010` 时 `0..100`，否则 `null`）、`train_progress`（1..6）与 `actions`（`idx=0` 及 `1..6` 的 `gains`/`ps`/`fail_rate`/`mate_count`/`has_xiaodeng`/`equip_ids`/`material_gains`）。
- **v1 响应与回退**：需返回 HTTP 200 JSON，含 `version=1`、匹配的 `request_id`、`status="ok"`、`best_idx (0..6)`、`model` 与完整覆盖 `0..6` 的 `results`（每项含 `idx`、有限浮点 `score`、`rank (1..7)`、`tag`）；外部相对分（允许负数）展示时去 `EV` 前缀并保留原生 `fail_rate` 提示，**绝不覆写官方 `EV`**。
- **隐私保护**：可选 `auth_token` 经 `Authorization: Bearer <token>` 仅发往本机回环，严禁写入日志、诊断反馈包或云同步。
