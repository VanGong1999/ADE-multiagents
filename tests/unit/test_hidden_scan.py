from dataclasses import replace

from omniocr.intake.pdf_classify import PageFeatures, classify, invisible_scan


def test_hidden_scan_recovery_never_promotes_native_evidence() -> None:
    f = PageFeatures(100, 0, 2, 0.5, 0)
    assert invisible_scan(f)
    assert classify(f).text_layer_trust == "untrusted"
    for other in (
        replace(f, visible_text_objects=1),
        replace(f, unknown_paint_objects=1),
        replace(f, invisible_text_objects=0),
        replace(f, vector_paths=1),
        replace(f, chars=0),
        replace(f, image_coverage=0.499),
    ):
        assert not invisible_scan(other)


def test_unknown_paint_does_not_authorize_native_reading() -> None:
    result = classify(PageFeatures(100, 1, 0, 0, 0, unknown_paint_objects=1))
    assert result.text_layer_trust == "untrusted"
    assert result.reasons == ["unknown_text_paint"]
