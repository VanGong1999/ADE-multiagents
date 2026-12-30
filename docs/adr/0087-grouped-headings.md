# 0087 · 多级表头与数字的归属 / Group and leaf headings

一张表可以把两个年份分别横跨「预算」和「实付」，第一列也没有纵向合并。仅靠纵向合并推断表头深度会忽略第二层。文档关系和双读比较共用规则，要求顶行至少两个格、有横向分组、分组下存在多个不同的非空文字子标题，且其下有对应数值。纯数字分组限四位年份。带网格问题的表不新增此类推断。跨页表头的数字发生变化时，即便有「续」也不能容忍为一个普通错字。合并金额跨越不同单位时不记录单侧表头归属。

交叉比较仍要求同一渲染、相同格线、无跨格文字和可核验的读数。任一版具备两层分组证据即可提醒复核，原文和定位分别取自各版本。一个数字可能关联多层差异，列差异最多展示四个来源。对最多四层的单列值展示本版表头路径。上下文提醒不授予自动通过权限。历史关系版本保持原样，新建关系使用 relations@2。

A grouped year can cover several numeric columns. Preserve both the group and the individual child heading, with separate evidence per revision. Disagreements affect only covered cells. Labels never transfer between documents or OCR readings.
