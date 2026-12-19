> Illustrative synthetic example only (合成示例节选，非官方测试结果)

# 分析简报 (complete)

交付文件：result.json, report.md, evidence_matrix.csv, subquestion_trace.csv, tool_trace.json, gate_report.json。

关键结论：
- 分母: 9源/10记录 (纳入5/排除4/重复1/待定0) · 检索去重 8→5
- 结论: 晴天观察到短期降温，雨后未复现。先补测室内终点，再决定是否扩建。
- CF01: 晴天降温，雨后持平或升温 → 保留分层结果，不合并估计
- G01: 无屋面类型关联的长期室内随访 (排除 S07:p1:l2) → 同楼配对跨季记录室内温湿度与盲评问卷
- [C01] 五份独立文件报告有普通屋面对照的午间测量。 [S01:p1:l2]
- [C03] 雨后两栋分别升温 1 °C 和无温差。 [S02:p1:l2]
限制与缺口：局限: 天气与楼栋混杂，未报告方差或长期结局。；局限: R01 标签来自参考区，按正文记录年份及 DOI。

PASS 时简报、partial_diagnostics.json、state.json 与 gate_report.json 同步刷新为 complete；
简报控制在 ≤400 tokens / 2400 字符，含实质结论、分母、CF/G、局限与交付路径，无 partial 残留。

降级对照（同为合成示例）：锚点缺失时 Gate 5 退出 2，简报标题变为
`# 分析简报 (partial)`，并追加一行 `阻塞: Gate 5: report or claim links ['C01']` 与恢复命令；
result.json 仍保留全部 claims 与 evidence_matrix，绝不以空壳覆写。
不可读 PDF 会进入 blocking_issues 与 uncertainty，注明“material unavailable or unreadable”。
