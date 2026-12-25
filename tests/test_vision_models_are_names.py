"""An OpenRouter model in `.vision.json` that isn't text is no model: `true` and `5` were read as
models called "True" and "5", and asked."""

from __future__ import annotations

import json

from reefarr.verify import vision


def test_only_text_is_a_model(tmp_path):
    path = tmp_path / ".vision.json"
    path.write_text(json.dumps({"openrouter_key": "k" * 20, "openrouter_models": [
        True, 5, None, 1.5, ["c/d"], {"e": 1}, "a/b-vl:free", "two words", "c/d"]}), encoding="utf-8")
    assert vision.status(path)["openrouter_models"] == ["a/b-vl:free", "c/d"]
    assert [c["model"] for c in vision.settings(path)] == ["a/b-vl:free", "c/d"]
