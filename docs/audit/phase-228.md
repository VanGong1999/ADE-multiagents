# Phase 228 · Mac 合同签订日期归属

[判断规则](../adr/0145-prior-signing-dates.md) · [本地回放汇总](evidence/phase-228/replay.json) · [安装包检查](evidence/phase-228/package.json)

## 批量复现

在已配置 E04 和中文字体的本机环境运行以下命令。去掉 --dates 可单独检查旧价样例。

```sh
PYTHONPATH=.:src .venv/bin/python tools/check_contract_amendments.py --dates --cli var/phase228-final/bin/omniocr
```

六份合成采购合同各包含两次旧日期和一次本次日期。核对生成器和两版输入的 PDF 字节完全一致。使用已安装的 CLI 通过 check_inputs 批量处理，自动选择模板。两次均命中采购合同模板。

| 版本 | 签订日期正确 | 全部字段正确且有引用 |
| --- | ---: | ---: |
| [227](evidence/phase-228/before.json) | 0/6 | 30/36 |
| [228](evidence/phase-228/after.json) | 6/6 | 36/36 |

旧版均显示冲突且首选旧值。新版六项日期均为暂定，逐项核对唯一引用的原文区间。金额仍需审核。这个结果只衡量上述标签场景的抽取效果。

## 回归与范围

- 已安装两版分别回放 13 份开发合同的 88 页既有 OCR，78 个字段序列化摘要全部相同。没有重新识别原件，也没有对照独立人工真值。
- 新测试初次使用行内偏移核对文档级坐标，8 项断言失败。改用全文切片后单文件 56 项通过。含该文件在内的合同、抽取、复核单元测试 409 项通过。
- Ruff、mypy、39 项依赖、工作台资源、CPU 批次和四项制品摘要检查通过。未调用外部服务。Linux 延后。正式发布仍见[发布检查](release.md)。
