# ADR 0084 · 多页扫描件的内存占用 / Raster memory

决定在隔离解析进程里按需转换像素。预检逐帧检查并只保留页面描述。渲染直接请求指定帧，在复制像素前检查页序号和像素上限。导出可搜索 PDF 时，每次将一页送入 PDFium。解码库可能仍需读取其他帧的目录或动画依赖，PDFium 会保存输出文档，内存占用仍取决于输入和导出规模。

高位深灰度按整页确定黑白点，每次最多转换 262,144 个像素。透明图分块计算白底合成，保留独立 Alpha 和原图坐标。块边界不能改变四舍五入或调色板处理。保留调用方主动获取全部帧的兼容接口。生产预检、渲染和导出均不调用该接口。

输入仅尝试 PNG、JPEG、TIFF、WebP、BMP 解码，内部光栅 PDF 通道仅接受 PNG。解析进程的 Python 审计钩子拒绝导入未使用的 Pillow ImageMath 及其本机扩展。该措施只能限制相应导入路径，不修复已安装依赖，不替代进程隔离或供应链审计。继续按锁文件运行完整依赖扫描，不跳过 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)。

The worker streams page inspection and PDF conversion and requests a single working frame for rendering. Conversion uses page-wide intensity bounds and bounded temporary arrays. The source and page numbering remain unchanged. The import guard is defence in depth. Upstream remediation and a clean dependency audit remain required for release.

[本机验证记录 / Local measurements](../audit/phase-164.md)
