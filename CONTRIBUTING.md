# 参与贡献 HoopCoach

感谢你想一起打磨 **HoopCoach**！不管你是会写 Python 的开发者，还是刚入坑的《篮球少女》玩家，都可以用最轻松的方式帮到大家。

## 5 分钟跑通本地测试

日常跑核心单测不需要安装游戏，也不依赖私有脚本：

```bash
# 1. 克隆公开仓库（Python 3.10+）
git clone https://github.com/EjuneG/HoopCoach.git
cd HoopCoach

# 2. 仅跑 EV / 状态机 / 回放 / 工程守卫：纯标准库零依赖直接跑
python3 -m unittest tests/test_engineering_guards.py tests/test_blizzard_archive_replayer.py

# 3. 跑完整公开快速测试集（与 PR CI 一致；视觉/渲染单测需 Pillow）
pip install -r requirements.txt
python3 scripts/run_tests.py --fast
```

- 仓库内置两份 `<15 KB` 的脱敏雪原（ch6）紧凑协议样本，方便直接调试解析与回放逻辑：
  - `tests/fixtures/sample_ch6_weekday_compact.txt`（平日训练、升温、建筑升级、雪灯祭、商店、暴风雪）
  - `tests/fixtures/sample_ch6_weekend_compact.txt`（周末商店、买 5 赠礼、扭蛋机、公园休养）
- 如果想启动桌面控制台，直接参考 [`requirements.txt`](requirements.txt) 与 [`README.md`](README.md)。

## 透明的双仓合入机制（放心提 PR）

HoopCoach 采用「主开发仓 + 纯只读公开仓」双仓结构：

1. 你向本公开仓提的 PR 通过审核和 CI（`.github/workflows/pr-test.yml`）后，会**优先在本公开仓直接点击 Merge 合入**，完整保留 GitHub 紫色 **Merged** 状态与你的贡献者记录；
2. 随后由维护者将该提交同步回主开发仓（cherry-pick / 合并），**绝不会在下一次版本导出时被覆盖丢失**。

## 核心工程红线

提代码 PR 前请顺手确认这 4 条底线：

- **`rt1` 运行壳零新增三方依赖**：Windows 便携包采用壳肉分离（`HoopCoach.exe` 冻结 Python 3.12 + `tkinter` + `Pillow`）。日常修复请只使用 Python 标准库与现有依赖，**不要新增三方包**，也不要随意修改 `config/app_meta.json` 的 `runtime_version`。
- **Windows 64 位 `ctypes` 安全**：涉及 Win32 API 的 `ctypes` 调用须显式声明 `argtypes` / `restype`，避免 64 位句柄溢出（`OverflowError`）。
- **外部只读、零侵入、零模拟操作**：严禁任何进程内存读取、DLL Hook、篡改游戏 `.archive` 资源包或模拟键鼠点击/挂机逻辑。
- **隐私脱敏**：任何日志样例、报错信息与单测 fixture 不得包含真实本地路径、用户名、UID 或 Token；提交前请确保 `tests/test_engineering_guards.py` 通过。

## 不会写 Python 也能贡献的 3 条路径

1. **游戏内一键反馈（带脱敏快照）**：遇到角标偏移、推荐异常或未收录事件，直接在桌面控制台点「反馈 Bug / 提建议」（或提交 [GitHub Issue](https://github.com/EjuneG/HoopCoach/issues)），附带自动脱敏的状态快照与截图就是最宝贵的排障线索。
2. **自定义流派 JSON 分享**：参考 [`docs/custom_strategy_guide.md`](docs/custom_strategy_guide.md) 调出一套好用的权重方案（`strategies/custom/*.json`），欢迎发到 Issue 或 [Discord 社区](https://discord.gg/h7N4PQKfF8) 与大家交流。
3. **文档与数据纠错**：发现剧情选项收益、技能/器材译名、机制说明或上手文档有误，直接点 GitHub 页面上的铅笔图标编辑对应 Markdown / JSON 提 PR 即可。
