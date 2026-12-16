# 重复抽取与科学冲突

用 row_id 关联输入快照、变更记录和人工队列。三元出处由 source_document_id、paragraph_id 或 table_id、row_index 构成。未给原生编号时使用资产相对名和文件内序号作为替代定位，不能宣称为原论文编号。核查 evidence_anchor、evidence_quote 及 provenance_links。参考文献区禁止作为读数证据。

候选组使用材料或物种、指标、目标单位。核对 pH、负载、初始浓度、温度、时间、溶剂、方法及计划附加条件。文献、样本、批次和重复编号独立约束身份。仅明确重复或同列续表的等价行可合并，绝对差上限 0.0001。merged_from_row_ids 含保留行。不能确认条件的候选保留待核。

同条件可跨来源比较。绝对差大于两绝对值较大者的 15% 或趋势相反时，报告 suspected_conflict。该阈值是筛查约定，不构成统计显著性。去除率越界、负浓度、pH 越界或绝对零度及以下另核，不改写读数。

队列按事件计数，一对冲突计一项。守恒汇总将未能产生单点的缺失和删失复核计入 unknown_unit_review_count 桶，关联和实体问题计入 unmapped_field_review_count 桶。具体原因以 reason 为准。分析值计数按原始数值单元格，副表条件行只进入行账、单元格账。
