import pytest

from soc_collector.framing import FrameKind, Framer


def msgs(frames):
    return [f.data for f in frames if f.kind is FrameKind.MSG]


def test_lf_framing():
    f = Framer()
    assert msgs(f.feed(b"<189>a=1\n<189>b=2\n")) == [b"<189>a=1", b"<189>b=2"]
    assert f.lf_frames == 2 and f.octet_frames == 0


def test_octet_counting():
    f = Framer()
    assert msgs(f.feed(b"8 <189>a=15 hello")) == [b"<189>a=1", b"hello"]
    assert f.octet_frames == 2


def test_octet_payload_may_contain_newlines():
    f = Framer()
    assert msgs(f.feed(b"7 a=1\nb=2")) == [b"a=1\nb=2"]


def test_mixed_framing_detected_per_frame():
    f = Framer()
    out = msgs(f.feed(b"3 abc\n<1>x=1\n4 wxyz"))
    assert out == [b"abc", b"<1>x=1", b"wxyz"]


@pytest.mark.parametrize("stream,expected", [
    (b"date=2026-01-01 a=1\ndate=2026-01-01 b=2\n", [b"date=2026-01-01 a=1", b"date=2026-01-01 b=2"]),
    (b"19 date=2026-01-01 a=119 date=2026-01-01 b=2", [b"date=2026-01-01 a=1", b"date=2026-01-01 b=2"]),
])
def test_byte_at_a_time_gives_same_result(stream, expected):
    f = Framer()
    out = []
    for i in range(len(stream)):
        out += msgs(f.feed(stream[i:i + 1]))
    assert out == expected


def test_digits_only_prefix_waits_for_more():
    f = Framer()
    assert f.feed(b"12") == []
    assert msgs(f.feed(b" hello world!")) == [b"hello world!"]


def test_forced_lf_mode_does_not_treat_digits_as_length():
    f = Framer("lf")
    assert msgs(f.feed(b"3 abc\n")) == [b"3 abc"]


def test_empty_lines_carry_no_message():
    f = Framer()
    assert msgs(f.feed(b"\n\r\na=1\n\n")) == [b"a=1"]


def test_oversize_lf_is_preserved_in_pieces():
    f = Framer(max_message_bytes=10)
    frames = f.feed(b"A" * 25) + f.feed(b"B" * 5 + b"\nok=1\n")
    big = b"".join(fr.data for fr in frames if fr.kind is not FrameKind.MSG)
    assert big == b"A" * 25 + b"B" * 5
    assert [fr.kind for fr in frames if fr.kind is not FrameKind.MSG][-1] is FrameKind.OVERSIZE_END
    assert msgs(frames) == [b"ok=1"]


def test_oversize_octet_is_preserved_in_pieces():
    f = Framer(max_message_bytes=10)
    frames = f.feed(b"30 " + b"C" * 12) + f.feed(b"C" * 18 + b"4 next")
    big = b"".join(fr.data for fr in frames if fr.kind is not FrameKind.MSG)
    assert big == b"C" * 30
    assert msgs(frames) == [b"next"]


def test_eof_keeps_unterminated_line_flagged_truncated():
    f = Framer()
    f.feed(b"a=1\npartial=")
    tail = f.eof()
    assert len(tail) == 1 and tail[0].data == b"partial=" and tail[0].truncated


def test_eof_keeps_incomplete_octet_frame_flagged_truncated():
    f = Framer()
    assert f.feed(b"10 abc") == []
    tail = f.eof()
    assert tail[0].data == b"abc" and tail[0].truncated


def test_no_bytes_lost_on_random_chunking():
    import random
    rnd = random.Random(7)
    lines = [bytes(rnd.choices(b"abcdefghij =\"", k=rnd.randint(1, 200))) for _ in range(500)]
    stream = b"".join(l + b"\n" for l in lines)
    f = Framer()
    out, i = [], 0
    while i < len(stream):
        n = rnd.randint(1, 97)
        out += msgs(f.feed(stream[i:i + n]))
        i += n
    out += msgs(f.eof())
    assert out == [l for l in lines if l.strip(b"\r\n")]
