# 能力登记 / Capability registry

源文件：`configs/engines/registry.example.yaml`，加载与校验：`omniocr.engines.registry.load_registry`。

| ID | 状态 | 说明 |
|---|---|---|
| E01–E05 | unverified | 服务接口需逐项核实。不记录地址/端口；`endpoint_ref` 为 null，任何调用被路由层拒绝。 |
| E06–E08 | disabled | 冷权重只登记，不加载。 |
| E09 Tesseract | observed_local | 安装后执行 `tesseract --list-langs` 核对所需语言。仅本地 argv 调用。 |
| FIXTURE | verified | 合成样本的确定性 provider，用于 mock 范围。 |
| DeepSeek OCR/Chat/Vision | disabled | FR-33：缺 Key 引用、额度、窗口与样本谱系审批（A4）。 |

不变量（由 `tests/unit/test_adr_compat.py` 检查）：无 URL/IP/端口字面量；E01–E05 不可为 verified；E06–E08 必须 disabled；DeepSeek 必须 disabled 且无 `endpoint_ref`。
