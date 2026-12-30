# CV 算子登记 / CV operator register (CV01–42)

由 `tools/cv_register.py` 从 `src/omniocr/cv/registry.py` 生成，请勿手改。
Generated from `src/omniocr/cv/registry.py` by `tools/cv_register.py`; do not edit by hand.

- **implemented**: 有像素算子或解码/守卫实现 / a pixel operator or decode/guard implementation exists.
- **tested**: 列出的测试文件含该算子的触发/正/负/组合/不可恢复用例与回映（若为几何）
  / the listed test file holds its trigger, positive, negative, combined, unrecoverable
  and (geometric) back-mapping cases.
- **enabled**: 默认是否在主流程启用。增强类默认 disabled，直至 dev 切分消融显示识别收益；
  decode/guard/diagnostic 按合同运行，不改像素或只产生只读诊断 / enhancement operators stay disabled until a
  development-split ablation shows a recognition gain; decode/guard/diagnostic roles run by contract.
- **ablation**: 登记表记录的算子消融，单独的组合实验见相关 ADR
  / registry-level ablation only. Separate workflow studies are linked below.

| ID | name | priority | role | implemented | tested | enabled | ablation |
|---|---|---|---|---|---|---|---|
| CV01 | orientation | P0 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV02 | deskew | P0 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV03 | perspective | P0 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV04 | dewarp | P1 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV05 | background_normalize | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV06 | clahe | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV07 | gamma | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV08 | glare_mask | P1 | diagnostic | yes | `tests/cv/test_cv_photometric.py` | yes | NOT_RUN |
| CV09 | impulse_denoise | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV10 | nlm_denoise | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV11 | deblock_demoire | P1 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV12 | unsharp | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV13 | motion_deblur | P2 | experimental | refused | `tests/cv/test_cv_contract.py` | no | NOT_RUN |
| CV14 | binarize | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV15 | polarity | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV16 | morphology | P1 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV17 | red_stamp | P0 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV18 | color_layers | P1 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV19 | watermark_layer | P1 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV20 | bleed_through | P1 | enhancement | yes | `tests/cv/test_cv_photometric.py` | no | NOT_RUN |
| CV21 | border_crop | P0 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV22 | small_text_upscale | P0 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV23 | tiling | P1 | guard | yes | `tests/cv/test_cv_geometry.py` | yes | NOT_RUN |
| CV24 | lined_table | P1 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV25 | lineless_table | P1 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV26 | spread_split | P1 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV27 | local_orientation | P1 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV28 | handwriting_roi | P1 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV29 | screen_capture | P1 | enhancement | yes | `tests/cv/test_cv_structure.py` | no | NOT_RUN |
| CV30 | formula_roi | P1 | enhancement | yes | `tests/cv/test_cv_structure.py` | no | NOT_RUN |
| CV31 | occlusion | P1 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV32 | learned_restoration | P2 | experimental | refused | `tests/cv/test_cv_contract.py` | no | NOT_RUN |
| CV33 | bit_depth_photometric | P0 | decode | yes | `tests/cv/test_input_boundaries.py` | yes | NOT_RUN |
| CV34 | alpha_icc | P0 | decode | yes | `tests/cv/test_input_boundaries.py` | yes | NOT_RUN |
| CV35 | mirror_candidate | P1 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV36 | page_content | P0 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV37 | roi_guard | P0 | guard | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV38 | multi_sheet | P1 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV39 | anisotropy | P1 | enhancement | yes | `tests/cv/test_cv_geometry.py` | no | NOT_RUN |
| CV40 | bounds_and_tiles | P1 | guard | yes | `tests/cv/test_cv_contract.py` | yes | NOT_RUN |
| CV41 | strike_annotations | P1 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |
| CV42 | form_controls | P1 | diagnostic | yes | `tests/cv/test_cv_structure.py` | yes | NOT_RUN |

通用 CV32 与 CV13 实验算子仍拒绝直接调用。CPU 的 [扫描修复](../adr/0026-scan-recovery.md)可单独启用受限匀速去模糊与红章分离，默认关闭。
Direct generic CV32 and CV13 calls remain disabled. The opt-in CPU scan recovery experiment measures axis-aligned motion and translucent red seals.
