# 0049 · 本地 PP-OCRv5 Mobile 与批量步骤

仅当 CPU 工作台配置了 `OMNIOCR_PADDLE_DIR` 时，E04 指向本机进程并作为首选引擎。未配置时沿用原 CPU 配置。其他配置的 HTTP E04 保持未验证。模型安装和推理分离，启动时核对四个文件，执行前再次核对实际加载的字节。模型和合同不进入发布包。

采用 PaddlePaddle 发布的 [检测模型](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det_onnx/tree/e6f4fa85f00e168c862bc462aebca69eef9b3d3d) 和 [识别模型](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_rec_onnx/tree/ed152b8b495f84de93cda5709d768548a9127622)。ONNX Runtime CPU 两线程，一次处理一页、一个文字区域。检测长边上限 1536，单行宽度上限 2048，行框回映到当前输入。适用于横排中英文。检测框扩展采用矩形近似。没有词级框、校准分数或 Tesseract 专用修复。关键字段继续审核。

macOS 逐次启动解释器，父进程每 25 ms 检查一次解析进程常驻内存，超限终止。采样可能错过瞬时增量，无法保证绝不内存不足。Linux 保留原有进程和地址空间控制。合成样本在 Mac 缺少 Linux 字体时使用系统字体，并单列生成器版本。

参考 [LandingAI ADE](https://docs.landing.ai/) 的解析、分类、分段、抽取和证据定位。批量面板显示本地实际执行节点。点击步骤查看文件、状态、用时，点击文件定位到该次运行。按需从结果中检查分段，未执行的分段不计为成功。无 LandingAI 网络调用。

复测小字用 `python tools/evaluate_mobile.py "$OMNIOCR_PADDLE_DIR"`。仅比较本实现的两个检测尺寸。每个标准行需完全匹配且框中心距预期行起点纵坐标小于 30 像素。四页使用同一模板和字体，不能推断业务表现。
