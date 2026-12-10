# a_earnings_leaders v1（T0001）— A 线基线

- 来源：v1 s1b_earnings_leaders v6（T0013 入场规则）原样移植；仅改 v2 规格字段（long_slots 8、short_slots 0、max_per_sector_long 3、max_per_sector_short 1）与插件 import。
- 层级：**dev**（未达 arena_candidate）。
- 门槛：D1 PASS（均值超额 +5.35%，4/6 年）；D2 PASS；**D3 FAIL**（均差 +0.051，p 0.443，125 对）；D4 PASS；D5 PASS（平均 R 0.68，盈亏比 2.56）；D6 PASS（R<−2 占 2.5%，最大回撤 34.8%，单笔最大亏损 3.5%）；**D7 FAIL**（最好年 2023 +37.6%，占六年超额之和 117%）；D8 PASS；D9 PASS（118 笔，每年 17–22）；D10 PASS。
- 年度超额（2020–2025）：+21.2 / −33.2 / +16.4 / +37.6 / +24.5 / −34.3 个百分点。
- 归因：STOP_WHIPSAW（62 笔被止损，占 42%）、2021/2022 SECTOR_CAPTURE_LOW、YEAR_CONCENTRATION（2023）。
- 判断：单笔 R 为正（中位 −0.82R、胜率 44%、平均盈利 +3.06R），收益靠少数右尾；配对检验不显著，说明选股增益与板块 beta 难以区分。最大回撤 34.8% 已贴近 35% 上限。
- 下一步：基线本身过不了 D3、D7；见 v2 的容量试验结论。
