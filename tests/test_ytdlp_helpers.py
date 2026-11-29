"""Unit tests for URL security validation and formatting helpers."""

from utils.helpers import format_duration, format_size, is_safe_public_url


def test_url_security_validation():
    assert is_safe_public_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is True
    assert is_safe_public_url("http://127.0.0.1/secret") is False
    assert is_safe_public_url("http://localhost:8080/admin") is False
    assert is_safe_public_url("http://192.168.1.1/router") is False
    assert is_safe_public_url("file:///C:/Windows/System32") is False
    assert is_safe_public_url("javascript:alert(1)") is False


def test_formatting_helpers():
    assert format_duration(125) == "02:05"
    assert format_duration(3665) == "01:01:05"
    assert format_size(5 * 1024 * 1024) == "5.0 MB"
