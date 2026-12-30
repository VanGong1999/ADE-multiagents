# 0082 · 可搜索 PDF 的 Unicode 映射 / Unicode search layer

旧版使用 Helvetica 写入所有语言。写入对象计数无法证明中文可搜索。新的隐藏层用 PDFium 的 [FPDFText_LoadCidType2Font 与 FPDFText_SetCharcodes](https://github.com/chromium/pdfium/blob/main/public/fpdf_edit.h) 建立每份文档独立的字符编号表。ToUnicode 只接收十六进制 UTF-16BE 序列，按最多一百项分组。最多使用 65535 个不同字符，超限中止。原件页面保留，文字对象只使用不可见渲染模式。

[度量字体构建脚本](../../tools/build_ocr_metrics.py) 使用 fontTools 4.69.1 从空表构造固定宽度矩形和空缺字形。仓库包含生成的 720 字节字体，运行时不需要 fontTools 或系统中文字体。矩形只决定不可见字符的尺寸，不负责显示字符。不要把这一层改为可见模式。原文的外观仍由原页面提供。

字词与行的可信框优先。仅为独立转录的原生或已对齐段落、单元格使用整块区域。保留区域粒度，搜索高亮不能证明单字位置。空结果、估计框、无框、缺少渲染图或已淘汰的文字不生成隐藏层。页面没有新增文字时仍可能有原生文本。定位缺口以 1 起算的物理页码记录。批量下载回执中的序号对应 ZIP 清单顺序。

同一行的词框不完整时使用有可靠坐标的整行。没有行框时保留可定位的词并报告缺口。对具有原页变换的 PDF，在插入前反投影到原页，逐框读取并去除首尾空白，完全相同才复用。其他位置的同名条目及数字差异不会合并。仅复用的页面不重新生成内容流。preserved 记录复用片段数，pages_without_added_text 保留未新增的原始含义，pages_without_coverage 仅列出既未新增也未复用的页。无可靠坐标的读数另行统计。

缓存键在原 format 列从 searchable_pdf_u1 更新到 searchable_pdf_u2，外部仍显示 searchable_pdf。旧导出记录和制品可按原 ID 获取，原件、修订和审核序列均不改写。旧清单没有新增统计时应视为未知。

The invisible layer uses document-local character codes and a ToUnicode map. A generated metrics-only font keeps the original visual layer independent of installed fonts. Search results in paragraphs and cells indicate regions, not measured character positions. Missing text-layer coverage is reported alongside the export. Preserve signed originals separately.

## Phase 158 · PDFium 导入边界

文字层生成器只接收沙箱工作进程已经加载的 PDFium 接口，导入辅助模块不再加载 PDF 解析库。未改变 Unicode 映射和不可见文字绘制逻辑。保留现有隔离测试和允许导入模块清单。
