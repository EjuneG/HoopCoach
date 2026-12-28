# AGENTS.md — HoopCoach 本地只读协作指南

本目录是《篮球少女：飞跃巅峰》(*Hoop Girls*) 玩家本地的 **HoopCoach** 运行目录（或公开源码仓）。你可以帮玩家分析本地战绩、笔记/器材库存并生成专属养成计划。

## 安全与防幻觉红线

- **严格只读**：禁止任何内存读取、DLL Hook、修改游戏文件或模拟键鼠点击脚本；只读取本目录生成的本地 JSON/Markdown 文件与游戏明文日志。
- **不凭印象心算笔记相性**：38 名角色的相性矩阵超过 1400 组，请用 `python3 src/note_advisor.py --char <角色>` 或 `--note <分数/角色>` 实算，只引用脚本验算结果。
- **圣山模拟战 / 无尽排阵铁律（先破盾、后加分）**：为玩家规划圣山模拟战/无尽阵容或对策卡前，**必须先读 `docs/holy_mountain_guide.md`**。严格按 **「① 破盾循环速度 > ② 胜率/篮板与防压制底盘 > ③ 吃满当期动作加分词条」** 排序，严禁只盯着扣篮/三分加分而凑不出破结晶技能；同时**严禁拿 `characters.json` 的 `style` 代替绝技/动作卡破盾属性**，也不可轻信游戏「绝密档案→技能组」UI 串表文案（须以「对抗思路」页签与 `docs/holy_mountain_guide.md` 为准）。

## 本地只读数据位置

- `data/runs/detailed_runs.json`：历史完赛战绩总表（主力、总评、六维、均回合 EV 损耗、器材满级回合等）。
- `data/runs/archive/<run_id>.json`：单局逐回合详细复盘。
- `data/note_pool.json`：已同步的已有角色（`owned_actors`）、自备笔记（`own_notes`）与好友笔记（`borrowed_notes`）。
- `data/equip_pool.json`：已同步的自有 SSR 器材与练度（`owned_cards`）。
- `data/hoopgirls/`：全图鉴静态数据（角色 `characters.json`、器材 `equipments.json`、相性矩阵 `inheritance_rules.json`）。
- `docs/verified_mechanics.md`：已验证的育成与实战机制真值库。
- `docs/holy_mountain_guide.md`：圣山模拟战 / 无尽通用结晶破盾铁律、4 Boss 轮转档案与器材动作卡属性速查表。

## 把专属养成计划自动展示到作战室（极简头像卡片模板）

只要在 `data/plans/` 下新增任意 `.md` 文件（例如 `data/plans/my_training_plan.md`，同时向下兼容旧路径 `docs/*_plan.md`），并在文件顶部加上 HTML 注释元信息，作战室的 **「计划与攻略」** 页签就会自动收录渲染，并生成可点击直达配装器的角色头像按钮。

### 排版原则（让玩家 2 秒扫完就能进游戏）

- **主视区极简**：避免密密麻麻的长段分析报告，直接用 **行动卡片** 讲清三件事——**练谁、笔记怎么带、目的**（每条尽量 1 行短句）。
- **配角色头像**：使用内置 `@{角色名}` / `@{角色名|短标}` 语法渲染圆形头像胶囊，点击即可直达该角色的备战配装器。
- **低频内容折叠**：底座盘点、外援速查表、概率与备忘等低频信息放进 `:::details 标题 ... :::` 折叠区，平时默认收起。
- **定向刷契合注意**：若希望产出带某主力专属契合（`#501`）的种马笔记，建议「笔记槽带该主力笔记 + 陪练位同步塞入该主力」双管齐下（托管不强求 7 阶彩笔记，仓库里的自备红笔记同样够用），并务必先用 `note_advisor.py` 实算相性分。

### 推荐模板（可直接复刻）

````markdown
<!--
plan_tag: 个人养成计划
plan_status: 进行中
plan_chars: 1002, 1011, 1030
plan_summary: 一句话总结当前冲分或刷彩笔记优先级
-->

# 🌈 我的阶段育成速查板

> **一句话主线**：写清当前最优先的 1～2 件事（不超过 2 行）。

## 一、日常托管 / 刷种马顺序

```plan-cards
badge: P0 优先
tone: accent
who: 降旗
notes: @{百目鬼|借 773} + @{澪奈|自备 545} （相性 30）
goal: 刷出 SF 2★/3★ 彩种马，同时博 @{百目鬼} 专属契合
tip: 陪练同步塞 @{百目鬼}
---
badge: P1 核心
tone: green
who: 千圣
notes: @{希雅|自备 612} + @{佐久间|自备 587} （相性 31）
goal: 刷 C 2★/3★ 种马，解锁 @{希雅} 彩 C
```

## 二、手操冲分 / 追彩顺序

```plan-cards
badge: 立刻发车
tone: green
who: 真崎
notes: @{闪堂|自备 587·PG1★} + @{林原|借 686·PG3★}
goal: 零等待冲彩 PG（39 优档）
---
badge: 轮换备选
tone: muted
who: 羽田 / 毒岛
pos: SG
notes: 自备 @{闪堂|587} + @{早濑|517}
goal: 补齐 SG 高星种马
```

## 三、按需查阅（默认折叠）

:::details 角色底座 / 备忘速查
| 位置 | 主力 | 现状 |
| :---: | :--- | :--- |
| **PG** | @{真崎} | 10738 底座已毕业 |
:::
````

### 语法字段速查

- **顶部注释**：`plan_chars` 填角色数字 ID（可在 `data/hoopgirls/characters.json` 查到，逗号分隔），用于生成右侧快捷直达栏。
- **行动卡片块**（```` ```plan-cards ````，卡片之间用 `---` 分隔）：
  - `who`：主控角色简称或数字 ID；支持 `角色A / 角色B` 渲染双人重叠头像，点击左侧头像区直接跳配装器。
  - `pos`：可选，覆盖默认位置标（如双人轮换时填 `SG`）。
  - `badge` / `tone`：可选优先级小徽章；`tone` 支持 `accent`（蓝·最优先）/ `green`（绿·就绪核心）/ `gold`（金·进阶）/ `muted`（灰·后手）。
  - `notes` / `goal` / `tip`：分别对应「笔记」「目的」「补充（可选）」，均支持内联 `@{角色名|短标}` 头像胶囊。
- **内联头像胶囊**：`@{角色名}` 或 `@{角色名|短标}`（如 `@{希雅|自备 612}`），自动匹配角色圆头像并支持点击跳配装器。
- **折叠区**：`:::details 标题` 开头、`:::` 结尾（写 `:::details open 标题` 可默认展开）。
- 写完后提醒玩家在作战室右上角点一下「刷新」即可看到带头像卡片的新计划。

## 代码修复与 Pull Request 守则（面向外部贡献者与 AI 助手）

当你受命修复本仓库的 Issue（尤其是带 `auto-report` / `from-app` 标签的客户端报错）时，请先阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 并遵守：

1. **运行快速单元测试与工程守卫**：提交 PR 前务必运行 `python3 scripts/run_tests.py --fast` 与 `python3 -m unittest tests/test_engineering_guards.py`（与 `.github/workflows/pr-test.yml` 一致；纯 EV/回放/守卫单测零外部依赖，视觉单测见 `requirements.txt`）。涉及雪原协议解析时，可直接复用 `tests/fixtures/sample_ch6_weekday_compact.txt` 与 `tests/fixtures/sample_ch6_weekend_compact.txt` 脱敏样本。
2. **双仓 PR 合入保障**：公开仓 PR 审核通过后会优先在公开仓直接 Merge（保留 GitHub `Merged` 贡献记录），随后同步回主开发仓，不会在下次版本导出时被覆盖。
3. **保持热更新外壳兼容（零新三方依赖优先）**：Windows 便携包采用壳肉分离（`HoopCoach.exe` 冻结 Python 3.12 + Tk + Pillow），日常修复优先仅使用 Python 标准库与现有依赖，**不要随意引入新三方包**，也不要随意修改 `config/app_meta.json` 的 `runtime_version`。
4. **跨平台与 Windows 64 位安全**：涉及 Win32 `ctypes` 调用必须显式声明 `argtypes`/`restype`（兼容 64 位句柄，防 `OverflowError`）；涉及 Tkinter 弹窗需考虑 1080p 150% 高 DPI 防截断；涉及日志/反馈上报必须保持用户名、路径与 Token 脱敏。
5. **严禁触碰反作弊红线**：绝不添加进程内存读取、DLL 注入、资源包篡改或模拟键鼠点击逻辑。
