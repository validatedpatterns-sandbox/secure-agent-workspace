import json

import pytest

from saw_kubernetes.prepare_gate import publish_model, verify


def test_publication_fences_stale_and_conflicting_jobs(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    for generation, model in [(1, "first"), (2, "second"), (1, "first"), (2, "second")]:
        publish_model(tmp_path, bundle, model, generation)
    assert json.loads((bundle / "model.json").read_text()) == {"generation": 2, "model": "second"}
    verify(bundle, {}, model_selector=True)
    with pytest.raises(ValueError, match="conflicting"):
        publish_model(tmp_path, bundle, "different", 2)
    with pytest.raises(ValueError, match="invalid"):
        publish_model(tmp_path, bundle, "../outside", 3)
    (bundle / "unexpected").touch()
    with pytest.raises(ValueError):
        verify(bundle, {}, model_selector=True)


def test_settings_are_published_with_the_model_and_can_be_cleared(tmp_path):
    """create -> update -> clear, as the gate Jobs of successive restarts."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    published = lambda: json.loads((bundle / "model.json").read_text())
    publish_model(tmp_path, bundle, "org/model", 1, {"thinking": "High", "maxTokens": "32768", "reasoning": ""})
    assert published() == {"generation": 1, "model": "org/model",
                           "settings": {"thinking": "high", "maxTokens": 32768}}
    publish_model(tmp_path, bundle, "org/model", 2, {"thinking": "high", "maxTokens": "16384"})
    assert published()["settings"] == {"thinking": "high", "maxTokens": 16384}
    publish_model(tmp_path, bundle, "org/model", 3, {})
    assert published() == {"generation": 3, "model": "org/model", "settings": {}}
    verify(bundle, {}, model_selector=True)


def test_a_publication_from_before_settings_gains_them_at_the_same_generation(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    publish_model(tmp_path, bundle, "org/model", 1)
    publish_model(tmp_path, bundle, "org/model", 1, {"maxTokens": "8192"})
    assert json.loads((bundle / "model.json").read_text())["settings"] == {"maxTokens": 8192}
    with pytest.raises(ValueError, match="conflicting"):
        publish_model(tmp_path, bundle, "org/model", 1, {"maxTokens": "4096"})


@pytest.mark.parametrize("settings", [{"thinking": "max"}, {"reasoning": "yes"}, {"maxTokens": "0"},
                                      {"contextWindow": "$(id)"}, {"temperature": "1"}, ["thinking"],
                                      {"maxTokens": 12}])
def test_invalid_settings_are_not_published(tmp_path, settings):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    with pytest.raises(ValueError, match="invalid"):
        publish_model(tmp_path, bundle, "org/model", 1, settings)
    assert not (bundle / "model.json").exists()
