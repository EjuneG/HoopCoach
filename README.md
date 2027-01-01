# HoopCoach

> 《篮球少女：飞跃巅峰》(*Hoop Girls*) 纯只读实时育成助手 · [**在线预览主页**](https://ejuneg.github.io/HoopCoach/)

[![主页预览](https://img.shields.io/badge/主页-HoopCoach_Pages-ff5126)](https://ejuneg.github.io/HoopCoach/)
[![纯只读零侵入](https://img.shields.io/badge/安全-纯只读_·_零注入-16a34a)](#safety)
[![Windows 绿色免装](https://img.shields.io/badge/平台-Windows_免装_Python-2563eb)](#quickstart)
[![增量更新](https://img.shields.io/badge/热更新-约_0.6_MB-d97706)](#quickstart)
[![Discord 社区](https://img.shields.io/badge/Discord-交流与反馈-5865F2?logo=discord&logoColor=white)](https://discord.gg/h7N4PQKfF8)

不用每回合挨个点开 6 项训练看角色、经理和器材在哪——纯只读监听游戏本地日志，直接把训练综合收益（EV）贴在按钮旁，**看着签直接选，刷局省心提速**；同步提供**开局笔记相性计算与 SSR 器材配装、选技/买药/扭蛋/剧情建议**，以及本地网页版战绩复盘。

![HoopCoach 游戏内实时贴身角标](docs/assets/screenshots/hud_live_demo.webp)

<a id="safety"></a>

> **安全说明**：100% 纯只读解析游戏明文日志（`Logs`），**零内存读取、零 Hook、不改游戏文件、零自动点击或挂机功能**，等同于自动同步数据的本地攻略计算器。

---

<a id="quickstart"></a>

## 3 步快速上手（Windows 免装 Python）

1. 前往 [**Releases 最新版**](https://github.com/EjuneG/HoopCoach/releases/latest) 下载 `HoopCoach-Windows-*.zip`，**完整解压**到任意目录（勿在压缩包内直接双击）。  
   <sub>下载慢可前往 [在线主页](https://ejuneg.github.io/HoopCoach/) 点「国内加速镜像」（支持 `gh-proxy.org` / 备用镜像双线加速）。</sub>
2. 双击 **`HoopCoach.exe`**，首次启动自动识别游戏目录；未识别时点 **「选择目录」** 选中游戏文件夹即可。
3. 正常打开游戏（建议**无边框窗口化**）开始育成，角标会自动贴在按钮旁。

- **省心更新**：客户端自带增量热更新（默认优先经由作者维护的 Cloudflare 加速节点拉取版本清单，不记录个人或设备信息），发现新版本后顶栏亮灯提示，确认后仅下载约 **0.6 MB** 补丁原地升级，不丢配置与历史战绩。
- **不挡视线**：角标 **100% 鼠标穿透**、不抢焦点；切到微信/浏览器、或进入过场剧情与比赛时自动隐藏。

---

## 核心功能

### 1. 游戏内贴身角标 & 紧凑浮窗
- **平日训练（看签直选）**：省去每回合挨个点开 6 项训练看支援角色、经理位置和器材落点的麻烦，直接把 6 选 1 综合收益（EV）、彩圈、雪原越冬合训温度/三建筑节奏与薪火之灯控体提示贴在按钮旁，看着选就行（特殊加训路线独立标注）。
- **全场景覆盖**：周末外出、商店买药、扭蛋、剧情分支、开局选人笔记与器材配装实时提示；技能三选一支持 **「🏆 评分 / ⚔️ 实战」双模式**一键切换。
- **出彩静默入库 & 自由切换**：结算/合成出 7 阶彩笔记后台静默记入本地笔记库，不弹窗打扰；可在「贴身角标」与「紧凑浮窗」间随时切换，自动适配常见屏幕比例。

### 2. 免命令行桌面控制台
双击即用，随时热切育成流派（**训练流 / 商店流**均经多轮实测验证；扭蛋流 / 小游戏流为**实验版**，欢迎抢先试用并通过 Issue / 反馈共建）、选技模式（评分 / 实战）与单属性偏科，或一键脱敏提交 Bug 反馈；关闭窗口默认**最小化到系统托盘**常驻后台，贴身角标与出彩自动入库不中断。

![HoopCoach 桌面小控制台](docs/assets/screenshots/desktop_console.png)

### 3. 本地网页作战室（智能配装 · 跟拍 · 刷彩 · 复盘）
在控制台点击 **「打开作战室 ↗」**，可一站式管理个人库存、智能开局配装与战绩复盘：
- **实盘笔记与器材智能配装**：选定要练的角色与目标模式（**🏆 评分** / **⚔️ 实战**，实战模式支持目标位置与 PVP 2+2 / 3+1 切换），自动从你的自备笔记、好友可借笔记与 SSR 器材库中算出最优双笔记（优先「雪原的历练」踏雪游龙笔记，兼顾相性与位置适性）及含「薪火之灯」的 **实盘 4+借1** 器材方案。
- **无感跟拍对齐**：在控制台或作战室点 **「📷 跟拍笔记 / 器材」**，切回游戏顺手滑一圈列表即可纯只读全量同步笔记（支持 `仅彩 / 彩+红 / 彩+红+金` 三联切换）与 SSR 器材。
- **笔记规划（测试版）& 相性沙盒**：在「笔记规划（测试版）」按目标主力一键查看**同位托管稳刷 / 1同1跨实战搭配 / 跨位手操 3 步 SOP**，并支持双笔记自由试算与单卡跨位适性反查；总览与复盘页查看 5 位置最高分底座、评分走势、逐回合决策复盘（含营地温度与建筑回看）与战斗复盘。
- **今日进度 & 多端漫游**：自动汇总当天圣山、竞技场与好友/协会借用次数（凌晨 5 点重置，支持手机端手动补记），支持日间 / 夜间 / 随系统切换与可选的端到端加密多端同步。

![本地作战室：实盘笔记与器材智能配装](docs/assets/screenshots/dashboard_loadout.png)

![本地作战室：战绩总览与评分走势](docs/assets/screenshots/dashboard_overview.png)

![本地作战室：单局深度复盘](docs/assets/screenshots/dashboard_replay.png)

---

## 常见问题

- **Windows Defender 提示“已保护你的电脑”？**  
  个人开源打包未购置商业签名证书，点 **「更多信息」→「仍要运行」** 即可；也可直接拉源码运行或通过 GitHub Actions 自行构建。
- **需要手动录入角色、笔记和 SSR 器材吗？**  
  不需要逐条手填，但**单靠日志自动同步可能不全**——纯只读日志与本地缓存只记录近期上场育成、点看过、强化突破或结算新出的内容，压箱底未上场的旧库存可能扫不到，推荐按需配合补齐：
  1. **日常自动同步**：正常开游戏或在控制台/作战室点 **「扫描历史战绩」**，会自动收录近期练过的角色、带过场的笔记与器材；结算/合成出 7 阶彩笔记也会自动入库。
  2. **全量盘点推荐跟拍**：在作战室「笔记与配装」开 **「📷 一键跟拍」**，切回游戏滑一圈笔记或器材列表即可纯只读补全库存。
  3. **SSR 器材支持手动补录**：未上场的 SSR 器材或突破/觉醒等级有偏差时，也可直接在作战室器材区手动补录、改练度或标为未拥有（未收录的新角色在游戏选人页点开或练一局即可同步）。
- **点右上角 × 关掉控制台后，程序还在后台运行吗？**  
  默认会最小化到系统托盘，保持实时角标与出彩自动入库运行；想彻底关闭请右键托盘图标选 **「退出 HoopCoach」**，或在控制台「设置」里取消最小化到托盘。
- **进游戏后没看到悬浮角标？**  
  1. 先确认控制台顶部显示 **「✅ 已连接」**；
  2. 大厅、纯剧情、加载与比赛界面会自动隐藏，进入选人或训练页即显示；
  3. 游戏建议设为 **无边框窗口化 / 窗口化**（副屏使用可关闭「仅游戏前台显示」）。

> **自带 AI 助手玩法（可选）**：根目录内置轻量 [`AGENTS.md`](AGENTS.md)，如果你平时使用 Claude Code / Cursor / Codex / Antigravity 等 AI Agent，可直接让它只读分析你的本地战绩与库存，在 `data/plans/*.md` 生成专属养成计划，作战室「计划与攻略」页会自动渲染。

---

<details>
<summary><b>开发者源码运行 / 本地构建（点击展开）</b></summary>

需要 Python 3.10+ 与 `tkinter`（安装 `pillow` 开启 Windows 贴身角标，未安装时自动回退紧凑浮窗；依赖说明见 [`requirements.txt`](requirements.txt)）：

```bash
pip install -r requirements.txt

# 启动桌面控制台 + 实时 HUD
python src/win_launcher.py

# 启动本地作战室网页
python src/dashboard_server.py --open

# 跑公开快速单测（与 PR CI 一致）
python3 scripts/run_tests.py --fast
```

本地构建 Windows 绿色包：

```powershell
pip install pyinstaller pillow
pyinstaller --noconfirm --clean packaging/lqsncoach.spec
```

</details>

---

## 社区与反馈

遇到贴身角标遮挡、游戏更新后识别异常，或者想交流流派策略、笔记配装与新功能建议，欢迎加入 **[HoopCoach Discord 社区](https://discord.gg/h7N4PQKfF8)** 直接发截图交流，也可以在桌面控制台一键脱敏反馈或提交 [GitHub Issue](https://github.com/EjuneG/HoopCoach/issues)。

想一起改代码、补数据或分享自定义流派 JSON？先看一页速查的 **[CONTRIBUTING.md](CONTRIBUTING.md)**：公开仓 PR 审核合入后会**直接保留 GitHub Merged 贡献记录并同步回主开发仓**，不会在下一次版本导出时被覆盖。

<details>
<summary><b>☕ 请作者喝杯咖啡</b></summary>

<br>

HoopCoach 永久免费开源。如果它帮你省下了不少时间或刷出了心仪的高分，欢迎随心请作者喝杯咖啡，用于补贴域名与日常维护成本～

<p align="center">
  <img src="docs/assets/site/wechat_reward.jpg" alt="微信赞赏码" width="220" />
  &nbsp;&nbsp;&nbsp;&nbsp;
  <img src="docs/assets/site/alipay_qr.jpg" alt="支付宝收款码" width="220" />
</p>

</details>

---

## 开源协议与版权说明

- 本项目源代码基于 [**GNU General Public License v3.0 (GPL-3.0)**](LICENSE) 协议开源：欢迎学习、使用、二次开发与提交 PR；若对本项目进行修改并对外分发（包括打包后的可执行程序），须按 GPL-3.0 协议同步公开对应源代码。
- **第三方游戏素材声明**：项目内展示或引用的游戏角色立绘、头像、器材图标、名称与文本版权均归《篮球少女：飞跃巅峰》（*Hoop Girls*）原开发商与发行商所有。本项目为独立的非商业、纯只读玩家同好工具，与游戏官方无任何关联或背书关系。
