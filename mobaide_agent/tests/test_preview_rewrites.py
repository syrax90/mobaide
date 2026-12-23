"""Header rewrites and target checks of the preview proxy (PROTOCOL.md
"Dev-server preview"): no target can leave the grant's port, and the dev server
sees the request as if the browser were at http://localhost:<port>."""
from __future__ import annotations

import pytest

from mobaide.preview.rewrites import (
    parse_headers,
    rewrite_request_headers,
    rewrite_response_headers,
    valid_target,
)

PORT = 5173


class TestTarget:
    @pytest.mark.parametrize(
        "target",
        ["/", "/src/main.ts?t=1", "/../../etc/passwd", "/@fs/Users/me/x", "/%2F%2Fevil.com", "/a:9000/"],
    )
    def test_an_origin_form_target_is_accepted(self, target):
        assert valid_target(target)

    @pytest.mark.parametrize(
        "target",
        [
            "http://127.0.0.1:22/",
            "http://localhost:5173/",
            "//127.0.0.1:22/",
            "//evil.example/x",
            "127.0.0.1:22",
            "*",
            "",
            "/a b",
            "/a\r\nHost: evil",
            "/x#frag",
            "/caf\u00e9",
            "/" + "a" * 16384,
            None,
            ["/"],
        ],
        ids=[
            "absolute", "absolute same port", "scheme relative", "scheme relative host",
            "authority", "asterisk", "empty", "space", "crlf", "fragment", "non ascii",
            "too long", "null", "not a string",
        ],
    )
    def test_a_target_that_could_name_another_host_or_port_is_refused(self, target):
        assert not valid_target(target)


class TestRequestHeaders:
    def test_the_dev_server_sees_localhost_and_no_forwarding_header(self):
        out = rewrite_request_headers(
            [
                ("Host", "k7x2.preview.example"),
                ("Origin", "https://k7x2.preview.example"),
                ("Referer", "https://k7x2.preview.example/app/page?q=1"),
                ("X-Forwarded-For", "203.0.113.9"),
                ("X-Forwarded-Host", "k7x2.preview.example"),
                ("x-forwarded-proto", "https"),
                ("Forwarded", "for=203.0.113.9"),
                ("Connection", "keep-alive, X-Secret"),
                ("X-Secret", "listed by Connection"),
                ("Keep-Alive", "timeout=5"),
                ("Transfer-Encoding", "chunked"),
                ("Upgrade", "h2c"),
                ("Cookie", "a=1"),
                ("Accept", "text/html"),
            ],
            PORT,
        )

        assert out == [
            ("Host", "localhost:5173"),
            ("Origin", "http://localhost:5173"),
            ("Referer", "http://localhost:5173/app/page?q=1"),
            ("Cookie", "a=1"),
            ("Accept", "text/html"),
        ]

    def test_an_opaque_origin_stays_as_it_is(self):
        out = rewrite_request_headers([("Origin", "null")], PORT)

        assert out == [("Host", "localhost:5173"), ("Origin", "null")]


class TestResponseHeaders:
    @pytest.mark.parametrize(
        ("location", "expected"),
        [
            ("http://localhost:5173/x", "/x"),
            ("http://127.0.0.1:5173/x?y=1#z", "/x?y=1#z"),
            ("http://[::1]:5173/", "/"),
            ("http://0.0.0.0:5173", "/"),
            ("https://LOCALHOST:5173/x", "/x"),
            ("//localhost:5173/x", "/x"),
            ("/relative", "/relative"),
            ("http://localhost:3000/x", "http://localhost:3000/x"),
            ("http://localhost/x", "http://localhost/x"),
            ("https://accounts.example/login", "https://accounts.example/login"),
            ("http://user@localhost:5173/x", "http://user@localhost:5173/x"),
            ("http://localhost:5173//evil.example/", "http://localhost:5173//evil.example/"),
            ("http://localhost:5173/\\evil.example/", "http://localhost:5173/\\evil.example/"),
            ("javascript://localhost:5173/x", "javascript://localhost:5173/x"),
        ],
        ids=[
            "localhost", "ipv4 keeps query", "ipv6", "any address", "https and case",
            "scheme relative", "path", "other port", "no port", "other host", "userinfo",
            "open redirect slashes", "open redirect backslash", "other scheme",
        ],
    )
    def test_only_a_location_on_the_grant_port_becomes_a_path(self, location, expected):
        assert rewrite_response_headers([("Location", location)], PORT) == [("Location", expected)]

    def test_set_cookie_loses_domain_and_hop_by_hop_headers_are_dropped(self):
        out = rewrite_response_headers(
            [
                ("Set-Cookie", "sid=1; Domain=localhost; Path=/; HttpOnly"),
                ("set-cookie", "b=2;domain = .localhost ;Secure"),
                ("Connection", "close, X-Hop"),
                ("X-Hop", "1"),
                ("Transfer-Encoding", "chunked"),
                ("Content-Encoding", "gzip"),
                ("Content-Type", "text/html"),
            ],
            PORT,
        )

        assert out == [
            ("Set-Cookie", "sid=1; Path=/; HttpOnly"),
            ("set-cookie", "b=2;Secure"),
            ("Content-Encoding", "gzip"),
            ("Content-Type", "text/html"),
        ]


class TestHeaderList:
    @pytest.mark.parametrize(
        "raw",
        [
            {"Host": "x"},
            [["Host"]],
            [["Host", 1]],
            [["Bad Name", "x"]],
            [["X-Injected", "a\r\nHost: evil"]],
            [["X-Nul", "a\x00"]],
            [["X", "v"]] * 257,
            [["X", "v" * (256 * 1024)]],
        ],
        ids=["object", "pair too short", "value not a string", "bad name", "crlf", "nul", "too many", "too large"],
    )
    def test_a_malformed_list_is_refused(self, raw):
        assert parse_headers(raw) is None
