# 合成演练

从包根执行 `python3 -B examples/run_minimal_demo.py`，可加 `--stdlib-only`。四个材料分别为注释头主表、JSON 副表、带参考文献诱饵的 JSON 正文表（DOC_B/T_B）和带 BOM 的 JSONL。工单与规则仅作控制。minimal_case_replay.json 存放模型需写的示例契约和复核注记。脚本使用临时目录，输出摘要后自动清理。sample_outputs 只示意少数字段，不代表正式测试。
