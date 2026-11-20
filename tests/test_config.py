from selsnap.config import load_settings


def test_default_js_eval_is_readonly(monkeypatch):
    monkeypatch.delenv("SELSNAP_JS_EVAL", raising=False)
    assert load_settings([]).js_eval_mode == "readonly"


def test_js_eval_and_restore_flags():
    assert load_settings(["--js-eval", "off"]).js_eval_mode == "off"
    assert load_settings(["--js-eval", "full"]).js_eval_mode == "full"
    assert load_settings([]).restore_session is True
    assert load_settings(["--no-restore-session"]).restore_session is False
    assert load_settings(["--no-capture-logs"]).capture_logs is False
