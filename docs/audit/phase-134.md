# Phase 134 · 无需安装的双引擎体验

下载并解压仓库，双击 [index.html](../../web/public/demo/index.html)。也可以从工作台登录页进入。支持中文和英文，展示本地真实引擎预计算的合成库存、物资和检测表。放大争议格，点击关联数字，选择读数或留空，下载 JSON。实际文件仍需登录后上传。

![库存清单](evidence/phase-134/demo.png)

## 验证

- 在 Chrome 直接打开本地文件，切换语言，先选错再改为 g，第二份待复核，第三份选结果。检查最后一个关联框、放大及下载，三份值依次为 g、null、结果，未发出网络请求。退出 0。
- 执行 `npm --prefix web run build` 和 `npm --prefix web test`，退出 0，24 个文件共 81 项通过。隔离工作区运行 `npm run e2e -- production-ui.spec.ts -g "demo|OCR cross-check opens|batch OCR reopens"`，Chrome 5 项通过，退出 0。含批量重试和登录前弹窗下载。
- `python tools/check_preview_package.py` 通过，退出 0。[构建记录](evidence/phase-134/package.json)包含可复现 wheel 和隔离导出检查。源码包包含 7 个体验资源，安装包中的 7 个文件与源文件逐字节一致。全新环境安装后运行 `uv pip check` 退出 0，启动器返回 200，E01、E04、E09 可用。
- 另建隔离工作区，从已安装工作台登录页打开体验，再登录上传合成物资 PDF。E09 和 E04 按 200 DPI 比较，千克与干克影响两处，逐一点击两个数字和两个标签，4 个原图多边形均与当前版本匹配。退出 0。

![实际工作台版本对比](evidence/phase-134/context.png)

本轮未使用在线推理。结果仅覆盖定向测试，未重新跑完全量 CI。依赖扫描仍报告 Pillow 13.0.0 的 GHSA-rr9w-vmjp-9cg9，未列修复版本，项目许可待确认。仅本地预览。
