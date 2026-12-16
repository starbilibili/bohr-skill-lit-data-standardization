# 从原表到长表

每行保存 row_id、source_document_id、table_id 或 paragraph_id、row_index、material、metric、value、unit。行号可从 0 开始。主值采用十进制字符串或 JSON null。规范值、误差和区间按 target_unit 解释。状态见 value_status。

1. 先按清单设置 number_locale_policy，例如 {"D":"EU_comma_decimal"}。行标记优先。无声明的分组歧义须复核。JSON 数值应以字符串传递以保留末位零。
2. field_mappings 可写 [{"from":"reading","to":"value","table_id":"T"}]。未知列保留在 raw。按行区分 Na 与 NA，别名必须有词表或同一文献支持。
3. table_joins_and_continuations 可写 [{"primary_table_id":"T","continuation_table_id":"T2"},{"primary_table_id":"T","supplement_table_id":"S","join_keys":["sample_id"],"join_cardinality":"many_to_one"}]。文献标识始终参与关联。重复键禁止展开，孤立项查 unmatched_join_rows。
4. 单位表以维度编号和到基准单位的倍率表示，先乘源倍率再除目标倍率。速率 2.40 h^-1 除以 60 得 0.040 min^-1。摄氏绝对值加 273.15，温差和误差只缩放。ppm 只适用于已确认等效于 mg/L 的稀水溶液，须设置 ppm_equivalent_mg_L 为 true。跨质量与摩尔浓度需要明确的分子量，单位 g/mol。
5. 不把 ND、BLOD、<LOD、缺失、歧义、未知单位或缺 MW 当成零。区间保留两端和中点，中点不进入均值。± 后的误差未注明统计含义时用 unreported_error_basis。百分数和比例间需显式 fraction_scale 授权。
