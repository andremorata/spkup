from __future__ import annotations

import json
import socket
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import pytest

from spkup.config import AppConfig
from spkup.post_processing import (
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    apply_replacements,
    build_system_prompt,
    normalize_base_url,
    pack_openai_key,
    post_process,
    warm_up,
)


# ---------------------------------------------------------------------------
# Replacements
# ---------------------------------------------------------------------------


def test_replacements_are_case_insensitive() -> None:
    assert apply_replacements("Temple Base rocks", {"temple base": "Tempobase"}) == (
        "Tempobase rocks"
    )


def test_replacements_respect_word_boundaries() -> None:
    assert apply_replacements("speak up, speaker", {"speak up": "spkup", "speak": "X"}) == (
        "spkup, speaker"
    )


def test_replacements_handle_keys_with_symbols_and_backslashes_in_target() -> None:
    assert apply_replacements("use c++ now", {"c++": r"C\+\+"}) == r"use C\+\+ now"


def test_empty_replacements_return_text_unchanged() -> None:
    assert apply_replacements("hello", {}) == "hello"


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------


def test_system_prompt_includes_vocabulary_instructions_and_guards() -> None:
    prompt = build_system_prompt(["Tempobase", "spkup"], "Use formal tone.")

    assert "Tempobase" in prompt and "spkup" in prompt
    assert "Use formal tone." in prompt
    assert "never translate" in prompt.lower()
    assert "never answer" in prompt.lower()


def test_system_prompt_omits_empty_sections() -> None:
    prompt = build_system_prompt([], "")

    assert "Vocabulary" not in prompt
    assert "User instructions" not in prompt


# ---------------------------------------------------------------------------
# HTTP client against a local fake server
# ---------------------------------------------------------------------------


class _FakeServer:
    def __init__(self, status: int = 200, body: bytes = b"", delay: float = 0, location="") -> None:
        self.requests: list[tuple[dict, dict]] = []
        self.gets: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers["Content-Length"])
                outer.requests.append(
                    (dict(self.headers), json.loads(self.rfile.read(length)))
                )
                if delay:
                    threading.Event().wait(delay)
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                outer.gets.append(dict(self.headers))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args) -> None:
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _reply(content) -> bytes:
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


@pytest.fixture
def server_factory():
    servers: list[_FakeServer] = []

    def make(**kwargs) -> _FakeServer:
        server = _FakeServer(**kwargs)
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.close()


def _config(base_url: str, **overrides) -> AppConfig:
    overrides.setdefault("post_processing_approved_url", base_url)
    return AppConfig(
        post_processing_enabled=True,
        post_processing_base_url=base_url,
        post_processing_model="tiny-llm",
        vocabulary=["Tempobase"],
        post_processing_instructions="Keep it short.",
        **overrides,
    )


def test_local_success_sends_openai_compatible_request_without_auth(server_factory) -> None:
    server = server_factory(body=_reply("  Tempobase works.  "))

    with patch("spkup.keychain.keyring") as kr:
        result = post_process("temple base works", _config(server.base_url))

    assert result == "Tempobase works."
    kr.get_password.assert_not_called()
    headers, body = server.requests[0]
    assert "Authorization" not in headers
    assert body["model"] == "tiny-llm"
    assert body["temperature"] == 0
    assert body["messages"][0]["role"] == "system"
    assert "Tempobase" in body["messages"][0]["content"]
    assert "Keep it short." in body["messages"][0]["content"]
    assert "temple base works" in body["messages"][1]["content"]


def test_only_on_device_requests_bypass_the_proxy(server_factory, monkeypatch) -> None:
    local = server_factory(body=_reply("local"))
    proxy = server_factory(body=_reply("remote"))
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda _: False)
    monkeypatch.setattr(
        "spkup.post_processing._opener",
        urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy.base_url})),
    )
    config = _config(local.base_url)
    warm_up(config)
    assert post_process("private", config) == "local"
    assert len(local.requests) == 2 and not proxy.requests
    assert post_process("remote", _config("http://remote.example.invalid/v1")) == "remote"
    assert len(proxy.requests) == 1


def test_openai_provider_sends_legacy_bearer_key_to_approved_url(server_factory) -> None:
    server = server_factory(body=_reply("ok"))

    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.side_effect = lambda _, account: (
            "sk-secret" if account == KEYRING_USERNAME else None
        )
        result = post_process("raw", _config(server.base_url, post_processing_provider="openai"))

    assert result == "ok"
    assert kr.get_password.call_args.args == (KEYRING_SERVICE, KEYRING_USERNAME)
    assert server.requests[0][0]["Authorization"] == "Bearer sk-secret"


def test_think_block_is_stripped(server_factory) -> None:
    server = server_factory(body=_reply("<think>\nhmm\n</think>\n\nClean text."))

    assert post_process("raw", _config(server.base_url)) == "Clean text."


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": 500, "body": b"boom"},
        {"body": b"not json"},
        {"body": _reply("   ")},
        {"body": _reply("<think>only thinking</think>")},
        {"body": json.dumps({"choices": []}).encode()},
    ],
    ids=["http-error", "bad-json", "empty-reply", "only-think", "no-choices"],
)
def test_failures_fall_back_to_raw_text_and_warn(server_factory, caplog, kwargs) -> None:
    server = server_factory(**kwargs)

    with caplog.at_level("WARNING", logger="spkup.post_processing"):
        assert post_process("raw text", _config(server.base_url)) == "raw text"

    assert "local" in caplog.text and "tiny-llm" in caplog.text


def test_connection_error_falls_back_to_raw_text() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    assert post_process("raw", _config(f"http://127.0.0.1:{port}/v1")) == "raw"


def test_timeout_falls_back_to_raw_text(server_factory, monkeypatch) -> None:
    monkeypatch.setattr("spkup.post_processing.TIMEOUT_SECONDS", 0.2)
    server = server_factory(body=_reply("late"), delay=1)

    assert post_process("raw", _config(server.base_url)) == "raw"


def test_openai_without_key_falls_back_without_request(server_factory) -> None:
    server = server_factory(body=_reply("never"))

    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.return_value = None
        result = post_process("raw", _config(server.base_url, post_processing_provider="openai"))

    assert result == "raw"
    assert server.requests == []


def test_keyring_exception_falls_back_and_notifies_once(caplog) -> None:
    reasons = []
    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.side_effect = RuntimeError("keychain locked")
        config = _config("http://127.0.0.1:9/v1", post_processing_provider="openai")
        for _ in range(2):
            assert post_process("raw", config, reasons.append) == "raw"

    assert len(reasons) == 1 and "Enter it again" in reasons[0]
    assert "keychain locked" not in caplog.text


def test_api_key_never_logged(server_factory, caplog) -> None:
    server = server_factory(status=401, body=b"bad key")

    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.return_value = "sk-secret"
        with caplog.at_level("DEBUG"):
            post_process("raw", _config(server.base_url, post_processing_provider="openai"))

    assert "sk-secret" not in caplog.text


def test_success_logs_provider_model_and_latency(server_factory, caplog) -> None:
    server = server_factory(body=_reply("ok"))

    with caplog.at_level("INFO", logger="spkup.post_processing"):
        post_process("raw", _config(server.base_url))

    assert "provider=local" in caplog.text
    assert "model=tiny-llm" in caplog.text


def test_reasoning_effort_sent_when_set_and_omitted_for_model_default(server_factory) -> None:
    server = server_factory(body=_reply("ok"))

    post_process("raw", _config(server.base_url))
    post_process("raw", _config(server.base_url, post_processing_reasoning_effort=""))

    assert server.requests[0][1]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in server.requests[1][1]


def test_service_error_body_is_excluded_from_logs_and_notice(server_factory, caplog) -> None:
    body = json.dumps({"error": {"message": "private transcript and sk-secret"}})
    server = server_factory(status=400, body=body.encode())
    reasons: list[str] = []

    result = post_process("raw", _config(server.base_url), reasons.append)

    assert result == "raw"
    assert reasons == ["HTTP 400"]
    assert "HTTP 400" in caplog.text
    assert "private transcript" not in caplog.text and "sk-secret" not in caplog.text


def test_new_url_cannot_read_legacy_key_or_send_text(server_factory) -> None:
    server = server_factory(body=_reply("never"))
    config = _config(
        server.base_url, post_processing_provider="openai",
        post_processing_approved_url="https://foundry.example.test/openai/v1",
    )
    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.side_effect = lambda _, account: (
            "old-secret" if account == KEYRING_USERNAME else None
        )
        assert post_process("raw", config) == "raw"

    assert server.requests == []
    kr.get_password.assert_not_called()


def test_replaced_credential_is_ineligible_for_previous_worker_config(
    monkeypatch, server_factory
) -> None:
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: False)
    server = server_factory(body=_reply("never"))
    config = _config(
        server.base_url, post_processing_provider="openai",
        post_processing_key_url=server.base_url,
    )
    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.return_value = pack_openai_key("https://new.example.test/v1", "new")
        assert post_process("raw", config) == "raw"

    kr.get_password.assert_called_once_with(KEYRING_SERVICE, KEYRING_USERNAME)
    assert server.requests == []


@pytest.mark.parametrize("v2", [RuntimeError("access denied"), pack_openai_key("https://other.test", "other")])
def test_mac_reads_approved_legacy_key_when_v2_is_ineligible(monkeypatch, server_factory, v2) -> None:
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: True)
    server = server_factory(body=_reply("ok"))
    config = _config(
        server.base_url, post_processing_provider="openai",
        post_processing_key_url=server.base_url,
    )
    reasons = []
    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.side_effect = [v2, "legacy"]
        assert post_process("raw", config, reasons.append) == "ok"
    assert [call.args[1] for call in kr.get_password.call_args_list] == [
        "openai-api-key-v2", KEYRING_USERNAME,
    ]
    assert reasons == [] and server.requests[0][0]["Authorization"] == "Bearer legacy"


def test_retired_legacy_credential_cannot_be_used_even_if_readable(server_factory) -> None:
    server = server_factory(body=_reply("never"))
    config = _config(
        server.base_url, post_processing_provider="openai",
        retired_key_accounts=[KEYRING_USERNAME],
    )
    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.return_value = "legacy"
        assert post_process("raw", config) == "raw"
        kr.get_password.assert_not_called()
    assert server.requests == []


def test_redirect_cannot_forward_key_or_text(server_factory) -> None:
    other = server_factory(body=_reply("never"))
    server = server_factory(status=302, location=other.base_url)
    with patch("spkup.keychain.keyring") as kr:
        kr.get_password.return_value = "secret"
        config = _config(server.base_url, post_processing_provider="openai")
        assert post_process("raw", config) == "raw"

    assert server.requests[0][0]["Authorization"] == "Bearer secret"
    assert other.requests == [] and other.gets == []


def test_base_url_normalization_preserves_security_relevant_parts() -> None:
    base = "https://foundry.example.test/openai/v1"
    assert normalize_base_url(" HTTPS://FOUNDRY.EXAMPLE.TEST:443/openai/v1/ ") == base
    assert normalize_base_url("https://foundry.example.test:8443/openai/v1") != base
    assert normalize_base_url("http://foundry.example.test/openai/v1") != base
    assert normalize_base_url("https://foundry.example.test/other/v1") != base


def test_on_error_not_called_on_success(server_factory) -> None:
    server = server_factory(body=_reply("ok"))
    reasons: list[str] = []

    assert post_process("raw", _config(server.base_url), reasons.append) == "ok"
    assert reasons == []


def test_warm_up_asks_the_local_server_for_one_token(server_factory) -> None:
    server = server_factory(body=_reply("h"))
    config = AppConfig(post_processing_base_url=server.base_url, post_processing_model="gemma4:e4b")

    warm_up(config)

    (_headers, body), = server.requests
    assert body["model"] == "gemma4:e4b"
    assert body["max_tokens"] == 1


def test_warm_up_sends_nothing_to_cloud_providers(server_factory) -> None:
    server = server_factory(body=_reply("h"))
    warm_up(AppConfig(post_processing_provider="openai", post_processing_base_url=server.base_url))

    assert server.requests == []


def test_warm_up_swallows_server_errors(server_factory) -> None:
    server = server_factory(status=500)
    warm_up(AppConfig(post_processing_base_url=server.base_url))  # must not raise
