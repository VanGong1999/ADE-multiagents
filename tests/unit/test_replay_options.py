"""Reruns replay the exact schema snapshot a job pinned, never a newer "latest"."""

from __future__ import annotations

from omniocr.observability.deadletter import replay_options

BASE = {"dpi": 200, "languages": "chi_sim", "fields": [], "engines": ["FIXTURE"]}

REPLAY_BASE = {**BASE, "native_text": "off", "repair": "auto"}


def test_registry_pin_replays_its_version_and_drops_internal_keys() -> None:
    stored = {
        **BASE,
        "schema": {
            "source": "registry",
            "id": "sch_1",
            "name": "po",
            "version": 3,
            "digest": "x",
            "document": {},
        },
        "schema_request": {"name": "po"},
        "extractors": ["rules"],
    }
    assert replay_options(stored) == {
        **REPLAY_BASE,
        "schema": {"name": "po", "version": 3},
        "extractors": ["rules"],
    }


def test_template_and_inline_pins_replay_by_content() -> None:
    tpl = {
        **BASE,
        "schema": {"source": "template", "name": "vat_invoice"},
        "schema_request": {"template": "x"},
    }
    assert replay_options(tpl)["schema"] == {"template": "vat_invoice"}
    doc = {"type": "object", "properties": {}}
    inline = {**BASE, "schema": {"source": "inline", "name": None, "document": doc}}
    assert replay_options(inline)["schema"] == {"inline": doc}
    assert replay_options(BASE) == REPLAY_BASE
