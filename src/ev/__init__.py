#!/usr/bin/env python3
"""
ev — EV 评分引擎内部严格无环子包（单向分层 L0→L8，供 src/ev_engine.py 门面统一导出）。

分层拓扑（零循环依赖）：
- L0: constants
- L1: primitives
- L2: strategy
- L3: facility, run_pace, stamina
- L4: keep_gold, shop_core
- L5: blizzard, events, gacha
- L6: shop_advice, training, weekend_candidates
- L7: weekday_shop, weekend_shop, weekend_dp
- L8: weekend

注：保持 __init__.py 零运行期导入，避免直导任意子模块时触发部分初始化环路；
外部调用方优先通过 `ev_engine` 门面或按需显式导入 `ev.<submodule>`。
"""
