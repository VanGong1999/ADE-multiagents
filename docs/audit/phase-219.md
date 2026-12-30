# Phase 219 · macOS 混合批次字段和引用复核

[决策](../adr/0137-mixed-batch-evidence.md) · [第一批](evidence/phase-219/first.json) · [第二批](evidence/phase-219/second.json) · [打包验证](evidence/phase-219/package.json)

本地 CPU E04，200 DPI，关闭 PDF 文本层，自动选模板。两批各 12 份新生成的 PDF，24 份全部路由正确，24 个导出 ZIP 均通过校验。中英文收据各半，覆盖单价与行金额换列。发票有 1 至 4 行明细。

|类型|文件|应有字段|值完全匹配|引用通过|
|---|---:|---:|---:|---:|
|采购合同|8|48|48|48|
|增值税发票|8|132|132|132|
|采购收据|8|152|152|152|

第一批生成器中的 date 对应模板 sign_date，合同金额去掉分组逗号。初步脚本漏列收据单价，修订后重新生成并逐字节核对输入，按摘要关联原结果重新评分。第二批直接运行新脚本，退出码 0。两批使用 Phase 218 安装的 CLI，逐项比对 Phase 219 wheel 中 omniocr 下的 438 个文件，内容全部相同。本次改进评测，未改模型或推理代码。

在已配置本地模型和中文字体的项目环境中复现两批。

```sh
python -m tools.check_document_batch --engine E04 --seed 21900
python -m tools.check_document_batch --engine E04 --seed 21904
```

回归覆盖错页、错误来源、坐标错位、失效附加引用、合同与收据抽取。386 项通过，1 项被过滤。Ruff 和 mypy --explicit-package-bases 通过。Mac 预览包安装及四个文件摘要校验通过。

这些是固定布局合成开发样本，引用通过代表与文档内部记录一致，未独立标注每个框。不能推算真实合同准确率或替代 G3、G8。关键字段继续人工复核。未调用外部服务，Linux 暂缓。
