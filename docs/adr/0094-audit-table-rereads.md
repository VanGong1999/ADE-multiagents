# ADR 0094 · 双引擎表格复读与文字对齐

同一引擎未匹配的两行不能互为跨引擎拆分或合并依据。行框横跨空白区域时，只有完整逐词定位、目标唯一、原文完全相等、没有数字且覆盖充分的过宽行，才附在已有行上。保留原始框和所有候选，按需复核，独立支持数不增加。对比模式保持分离。

公开中文表单的配对测试显示，仅根据已填单元格增加来决定整表替换，可能损失已有正确读数。修复策略 v16 在审计模式下检查当前页，E04、E09 都成功时，将计划交由 E04 的未读表格复读转为人工核对。记录 audit_table_review，先于预算扣费和识别调用。单引擎、缺失一路、不同引擎及其他局部动作维持原策略。

工作台和 CLI 也允许显式关闭自动局部复读。重用已有 repair 选项、幂等指纹和恢复草稿，默认不改变工作区选择。禁用自动复读时不发送依赖它的自适应高分辨率请求。

Keep both OCR candidates when a padded line duplicates a precisely localized label. Route the affected paired table reread to review before spending its budget. This change does not validate automatic acceptance of critical fields.
