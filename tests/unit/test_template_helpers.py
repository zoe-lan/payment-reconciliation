"""Template filters used on the pages."""

from flask import render_template_string


def test_json_text_keeps_characters_and_escapes_html(app):
    with app.test_request_context():
        value = {"section": "SGD · Debits not realized", "x": "<b>"}
        html = render_template_string("{{ v|json_text }}", v=value)
    assert "SGD · Debits not realized" in html and "\\u00b7" not in html
    assert "<b>" not in html and "&lt;b&gt;" in html
