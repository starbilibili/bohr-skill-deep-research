# 从合成材料复跑

在提交包根目录执行以下命令。

```sh
python3 -B examples/run_minimal_demo.py
```

脚本创建新的 /tmp/synthesis-*，首行给出目录，末行 PASS 表示通过八项门禁且结果与快照相符。
中段打印人可读合成摘要（状态、分母、检索去重、门禁），倒数第二行仍是机器可读对照 JSON。
加 `--keep-out DIR` 可把 work/ 与 output/ 复制到 DIR 供评委检阅，例如
`python3 -B examples/run_minimal_demo.py --keep-out /tmp/demo-kept`。
加 `--stdlib-only` 强制 S2_STDLIB_ONLY=1 纯标准库路径，核心结果哈希与默认模式比特一致。
work 保存索引和审核记录，output 内有七份可检查产物（含 gate_report.json）。演示只写临时目录，便于保留多次运行进行比对。
用 [任务](minimal_case/task.md) 和 [清单](minimal_case/case.json) 对照九份纯文本源。
R01 的标签故意取自参考区，R10 再指向同一文件。S07 是室内证据缺口的近似反例。
[重放输入](minimal_case_replay.json) 提供人工撰写的计划、取证判断和草稿，模拟 Agent 的中间工作。
[输出快照](sample_outputs/expected_result_example.json) 由真实流程生成，仅额外加 _example_notice 标记。
[报告节选](sample_outputs/expected_report_excerpt.md) 与[简报节选](sample_outputs/expected_brief_excerpt.md)
展示句链、审计表与 partial 降级对照，均为合成示例，非官方测试结果。
快照只用于运行结束后的相等性检查，不参与检索或生成。所有研究、数据与标识均为虚构。

最后两行给出同一案例的工程对照与状态。基线逐请求扫描提取文本，保留书目和未补链草稿。
扫描数按实际执行的词次计，重复数扣除唯一词，书目和正文按不同锚点计，来源按命中正文的文件计。
句链要求同一行含结论 ID、原句和全部起始锚点。本例每句少于 12 个引证。
这项消融比较只检查检索与报告加工，不测试模型自主判断或正式题表现。
