"""Tests for the PTY-side Device Attributes interceptor (CLA-15 Part B)."""

from __future__ import annotations

import random

from mobaide.core.da_responder import (
    _DA_RE,
    _MAX_CARRY,
    DA1_REPLY,
    DA2_REPLY,
    DA3_REPLY,
    DaResponder,
    _csi_has_final,
)


def test_da1_stripped_and_reply_queued() -> None:
    r = DaResponder()
    out = r.process(b"hello\x1b[cworld")
    assert out == b"helloworld"
    assert r.pending_replies() == DA1_REPLY
    # Replies are drained on read.
    assert r.pending_replies() == b""


def test_da1_with_question_mark_prefix() -> None:
    r = DaResponder()
    out = r.process(b"\x1b[?c")
    assert out == b""
    assert r.pending_replies() == DA1_REPLY




def test_da2() -> None:
    r = DaResponder()
    out = r.process(b"\x1b[>c")
    assert out == b""
    assert r.pending_replies() == DA2_REPLY


def test_da3() -> None:
    r = DaResponder()
    out = r.process(b"\x1b[=c")
    assert out == b""
    assert r.pending_replies() == DA3_REPLY


def test_split_at_esc_boundary() -> None:
    r = DaResponder()
    a = r.process(b"foo\x1b")
    b = r.process(b"[cbar")
    assert a + b == b"foobar"
    assert r.pending_replies() == DA1_REPLY




def test_split_with_param_across_chunks() -> None:
    r = DaResponder()
    a = r.process(b"\x1b[?")
    b = r.process(b"0c done")
    assert a + b == b" done"
    assert r.pending_replies() == DA1_REPLY


def test_non_da_csi_passes_through() -> None:
    r = DaResponder()
    out = r.process(b"\x1b[31mred\x1b[0m")
    assert out == b"\x1b[31mred\x1b[0m"
    assert r.pending_replies() == b""




def test_long_sgr_not_carried_forever() -> None:
    # A long SGR sequence (24-bit colour) must not be over-buffered just
    # because it starts with ESC[.
    r = DaResponder()
    out = r.process(b"\x1b[38;2;255;0;0mred")
    assert out == b"\x1b[38;2;255;0;0mred"
    assert r.pending_replies() == b""




def test_multiple_da_in_one_chunk() -> None:
    r = DaResponder()
    out = r.process(b"\x1b[c\x1b[c")
    assert out == b""
    assert r.pending_replies() == DA1_REPLY + DA1_REPLY



class _ReferenceDaResponder:
    """The pre-fast-path algorithm, kept verbatim as the oracle for
    ``test_matches_reference_algorithm_on_random_split_streams``."""

    def __init__(self) -> None:
        self.carry = bytearray()
        self.pending = bytearray()

    def process(self, chunk: bytes) -> bytes:
        if not chunk and not self.carry:
            return b""
        data = bytes(self.carry) + chunk
        self.carry.clear()
        out = bytearray()
        i = 0
        n = len(data)
        while i < n:
            esc = data.find(b"\x1b[", i)
            if esc < 0:
                if data.endswith(b"\x1b"):
                    out += data[i:-1]
                    self.carry.append(0x1B)
                else:
                    out += data[i:]
                break
            out += data[i:esc]
            tail = data[esc:]
            if not _csi_has_final(tail) and len(tail) < _MAX_CARRY:
                self.carry.extend(tail)
                return bytes(out)
            m = _DA_RE.match(data, esc)
            if m:
                prefix = m.group(1)
                if prefix in (b"", b"?"):
                    self.pending += DA1_REPLY
                elif prefix == b">":
                    self.pending += DA2_REPLY
                elif prefix == b"=":
                    self.pending += DA3_REPLY
                i = m.end()
                continue
            out += data[esc : esc + 2]
            i = esc + 2
        return bytes(out)


# Weighted toward the bytes that build or break a CSI, so short streams hit
# DA queries, unfinished CSIs, long SGRs and lone trailing ESCs often.
_FUZZ_TOKENS = [
    b"\x1b", b"\x1b[", b"[", b"?", b">", b"=", b"0", b"1", b";", b"c", b"m",
    b"a", b"hello", b"\x1b[c", b"\x1b[>0c", b"\x1b[38;2;1;2;3m", b"\x1b[?2004h",
]


def test_matches_reference_algorithm_on_random_split_streams() -> None:
    # The fast path for chunks with no DA query must not change the output,
    # the queued replies or the carried tail for any input or split.
    rng = random.Random(20261217)
    for _ in range(3000):
        stream = b"".join(rng.choice(_FUZZ_TOKENS) for _ in range(rng.randint(0, 24)))
        cuts = sorted(rng.sample(range(len(stream) + 1), k=min(len(stream) + 1, rng.randint(0, 6))))
        chunks = [stream[a:b] for a, b in zip([0, *cuts], [*cuts, len(stream)])]
        actual, expected = DaResponder(), _ReferenceDaResponder()
        for chunk in chunks:
            assert actual.process(chunk) == expected.process(chunk), (stream, chunks)
            assert actual.pending_replies() == bytes(expected.pending), (stream, chunks)
            expected.pending.clear()
            assert bytes(actual._carry) == bytes(expected.carry), (stream, chunks)
