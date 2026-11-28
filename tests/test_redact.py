import logging

import httpx2

from ggdeals_mcp_lobster.redact import install_log_redaction, redact_text, redact_url


def test_redact_url_hides_key():
    u = "https://api.gg.deals/v1/bundles/active/?key=abc123&cursor=x&region=us"
    r = redact_url(u)
    assert "abc123" not in r and "key=***" in r and "cursor=x" in r


def test_redact_text_hides_urls_and_literal_secret():
    t = "GET https://api.gg.deals/v1/prices/by-slug/?slugs=a&key=s3cr3t failed; key s3cr3t"
    assert "s3cr3t" not in redact_text(t, "s3cr3t")


def test_httpx2_info_log_has_no_key(caplog):
    install_log_redaction(["s3cr3t"])
    caplog.set_level(logging.INFO)
    with httpx2.Client(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200))
    ) as c:
        c.get("https://api.gg.deals/v1/prices/by-slug/?slugs=a&key=s3cr3t")
    assert "s3cr3t" not in caplog.text


def test_filter_redacts_records_logged_by_httpx2(caplog):
    install_log_redaction(["s3cr3t"])
    caplog.set_level(logging.WARNING)
    logging.getLogger("httpx2").warning(
        'HTTP Request: GET %s "200 OK"', "https://api.gg.deals/v1/x/?key=s3cr3t"
    )
    assert "s3cr3t" not in caplog.text and "key=***" in caplog.text


def test_child_logger_record_is_redacted(caplog):
    install_log_redaction(["s3cr3t"])
    caplog.set_level(logging.WARNING)
    logging.getLogger("ggdeals_mcp_lobster.x").warning(
        "url %s", "https://api.gg.deals/v1/x?key=s3cr3t"
    )
    assert "s3cr3t" not in caplog.text and "key=***" in caplog.text


def test_install_twice_keeps_both_secrets(caplog):
    install_log_redaction(["first-secret"])
    install_log_redaction(["second-secret"])
    caplog.set_level(logging.WARNING)
    logging.getLogger("ggdeals_mcp_lobster.y").warning(
        "tokens %s and %s", "first-secret", "second-secret"
    )
    assert "first-secret" not in caplog.text
    assert "second-secret" not in caplog.text


def test_exception_traceback_is_redacted(caplog):
    install_log_redaction(["s3cr3t"])
    caplog.set_level(logging.WARNING)
    log = logging.getLogger("ggdeals_mcp_lobster.x")
    try:
        raise httpx2.ConnectError("failed: https://api.gg.deals/v1/x?key=s3cr3t")
    except httpx2.ConnectError:
        log.exception("failed")
    formatter = logging.Formatter()
    text = "\n".join(formatter.format(r) for r in caplog.records)
    assert "ConnectError" in text and "s3cr3t" not in text


def test_malformed_log_call_is_redacted(caplog):
    install_log_redaction(["s3cr3t"])
    caplog.set_level(logging.WARNING)
    log = logging.getLogger("ggdeals_mcp_lobster.z")
    log.warning("%s %s", "https://x/?key=s3cr3t")  # noqa: PLE1206
    assert caplog.records
    assert all("s3cr3t" not in r.getMessage() for r in caplog.records)


def test_overlapping_secrets_fully_redacted(caplog):
    install_log_redaction(["abc", "abcdef"])
    caplog.set_level(logging.WARNING)
    logging.getLogger("ggdeals_mcp_lobster.w").warning("token abcdef end")
    text = caplog.records[-1].getMessage()
    assert "***" in text and "def" not in text and "abc" not in text
