# ADR 0092 · 隐藏金额与文字层选择

PDFium 能从不绘制的文字对象中读取字符。早期检查仅识别显式隐藏模式。零透明度填充或描边、只生成裁剪路径的文字也可能含有金额，且与显示值不同。

在隔离解析进程中按绘制模式检查填充和描边。两者同时启用时保留任一有可见透明度的对象。只裁剪、显式隐藏、所有使用的通道均完全透明时，整页文字层不再作为识别依据。读取绘制状态失败也不信任文字层，且不能据此开启隐藏扫描件的几何恢复。保留原件和既有修订，用户可通过页级提示回查渲染图。此规则不能判断文字是否被后续图形遮挡或与背景同色。

The worker checks active fill and stroke channels before trusting PDF text. When paint state is unknown, the page requires raster recognition. Existing revisions remain unchanged.
