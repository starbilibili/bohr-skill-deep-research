> Illustrative synthetic example only (合成示例节选，非官方测试结果)

# synthetic-roofs · complete
问题: 校园反射涂层能否降温，能否推及长期室内舒适度？
分母: 9源/10记录 (纳入5/排除4/重复1/待定0) · 检索去重 8→5
结论: 晴天观察到短期降温，雨后未复现。先补测室内终点，再决定是否扩建。
- [C01] 五份独立文件报告有普通屋面对照的午间测量。 [S01:p1:l2]
- [C03] 雨后两栋分别升温 1 °C 和无温差。 [S02:p1:l2]
CF01: 晴天降温，雨后持平或升温 → 保留分层结果，不合并估计
G01: 无屋面类型关联的长期室内随访 (排除 S07:p1:l2) → 同楼配对跨季记录室内温湿度与盲评问卷
局限: 天气与楼栋混杂，未报告方差或长期结局。
产物: result.json · report.md · evidence_matrix.csv · subquestion_trace.csv · tool_trace.json

降级对照（同为合成示例）：锚点缺失时 Gate 5 退出 2，简报首行变为
`# synthetic-roofs · partial`，并追加一行 `阻塞: Gate 5: report or claim links ['C01']`；
result.json 仍保留全部 claims 与 evidence_matrix，绝不以空壳覆写。
不可读 PDF 会进入 blocking_issues 与 uncertainty，注明“material unavailable or unreadable”。
