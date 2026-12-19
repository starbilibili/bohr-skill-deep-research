## 好任务

研究者、证据复核者与选题决策人在决定“一个方向是否值得继续投入”时，常面对同一类困境：
同一研究多条记录、测量条件不一致、反例藏在表格与参考文献区。人工逐条回查九份材料往往要花数小时，
一次错误的“平均结论”就会误导下一轮实验与预算。
本 Skill 把多来源材料变成可复核的证据链：每项取舍挂靠原文，每个冲突保留双边。
与 Bohrium 研究场景的接口：把 case.json、task.md 与材料放入 /input，即可复用同一套筛选与编译流程。

在提交包根目录复现合成案例（Python 3.9+，纯标准库，离线可跑）：

```sh
python3 -B examples/run_minimal_demo.py
```

## 好作品

评委 3 分钟路径：跑上面一条命令 → 打开演示目录 output/report.md 找 [C01] 所在行 → 按行内锚点回查 examples/minimal_case/sources/S01.md 的原句
→ 看 work/gate_report.json 的 gates 与 next_action。失败时 output/result.json 仍是完整 partial 候选，不会空壳覆写。

七份产物（output/）：result.json 契约结果 · report.md 综合判断与八张审计表 ·
evidence_matrix.csv 逐记录纳排 · subquestion_trace.csv 子问题轨迹 ·
tool_trace.json 参数/重试/回放轨迹 · gate_report.json 八门禁状态 · final_reply_brief.md 决策简报（≤400 tokens）。
八项门禁：来源版本、契约校验、证据复算、双表一致、报告句链、运行轨迹、交付完整性、简报与状态刷新。

目录速览：SKILL.md 操作规程 · scripts/ 十个脚本与 harness_core/ Card A 底座 · schemas/ 三份结构契约 · resources/ 判断规则与报告模板 · examples/ 合成案例与重放 · GITHUB_URL.txt 公开仓地址。

三步替换自己的研究语料：1) 把你的 case.json、task.md 与材料放入 /input；2) 跑 skill_runner.py plan --emit-skeleton，按 skeleton_hints.json 填 plan.json 与 payload.json；3) skill_runner.py run-auto 单命令取回七份产物，失败用 --resume-from 续跑。
被其他 Skill 调用的单入口最小接口（只读 /input，仅写 /app/work 与 /app/output）：

```sh
python3 -B "$S/scripts/skill_runner.py" inventory --input "$I" --work "$W" --output "$O" --bootstrap
python3 -B "$S/scripts/skill_runner.py" plan --input "$I" --work "$W" --output "$O" --emit-skeleton
python3 -B "$S/scripts/skill_runner.py" run-auto --input "$I" --work "$W" --output "$O"
```

MIT 许可；安装、权限与故障恢复见 [README.md](README.md)，演示口径见 [examples/README.md](examples/README.md)。

## 好效果

**仅为本地合成验证，不代表官方测试集得分或排名。**

差异化主张：把“排除式空白（挂靠被排除原文与实查词）＋结构化双边冲突裁决 CFxx＋结论/原句/锚点同行锁”固化为离线可复算门禁，而不是停留在文字描述。
合成案例含九源十记录：两条记录指向同一文件，一条标签混入书目年份和 DOI。

| 本地合成指标（非官方分数） | 简单基线 | Skill |
|---|---:|---:|
| 执行扫描数 | 8 | 5 |
| 重复扫描数 | 3 | 0 |
| 书目命中行 | 1 | 0 |
| 不重复正文命中行 | 10 | 10 |
| 正文命中来源 | 9 | 9 |
| 含原句与完整位置的结论 | 0 | 4 |

可复算命令：`python3 -B examples/run_minimal_demo.py`（末尾 JSON 给出六项对照，独立复算 6/6）；
`python3 -B scripts/self_check.py` 离线全链与合规自检。本地复算秒级完成，简报控制在 400 tokens 内。

冲突保留反例（晴天 -3/-2/-1°C vs 雨后 +1/0°C）：

```text
基线：把五份文件直接平均成“降温 1°C”，或只写“尚存争议”，气象差异被抹平。
Skill：CF01 保留“晴天降温，雨后持平或升温”的双边证据与机制解释，
裁决“保留分层结果，不合并估计”，残余分歧“缺同楼跨天气重复测量”。
若锚点缺失或伪造，Gate 5 退出 2，保留完整 status="partial" 候选与精确
blocking_issues，简报直接给出首条修复提示，绝不以空壳覆写交付件。
```

以上只衡量合成输入上的工程行为，不声称模型质量提升、文献穷尽、实验完成或任何官方成绩。
