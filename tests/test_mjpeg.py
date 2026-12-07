"""Splitting the engine's /preview multipart stream into JPEGs."""

from castwright_booth.mjpeg import MjpegParser, boundary_of


def part(body: bytes, boundary: str = "cwframe", length: bool = True) -> bytes:
    head = f"--{boundary}\r\nContent-Type: image/jpeg\r\n"
    if length:
        head += f"Content-Length: {len(body)}\r\n"
    return head.encode() + b"\r\n" + body + b"\r\n"


def test_boundary_from_the_content_type():
    assert boundary_of("multipart/x-mixed-replace; boundary=cwframe") == "cwframe"
    assert boundary_of('multipart/x-mixed-replace;boundary="--abc"') == "abc"
    assert boundary_of("") == "cwframe"


def test_whole_parts_in_one_read():
    p = MjpegParser()
    assert p.feed(part(b"\xff\xd8one\xff\xd9") + part(b"\xff\xd8two\xff\xd9")) == [
        b"\xff\xd8one\xff\xd9",
        b"\xff\xd8two\xff\xd9",
    ]


def test_parts_split_anywhere_across_reads():
    stream = part(b"A" * 50) + part(b"--cwframe inside the body") + part(b"C" * 7)
    for size in (1, 2, 3, 7, 13, 64):
        p = MjpegParser()
        got = []
        for i in range(0, len(stream), size):
            got += p.feed(stream[i : i + size])
        assert got == [b"A" * 50, b"--cwframe inside the body", b"C" * 7], size


def test_a_part_without_a_length_ends_at_the_next_boundary():
    p = MjpegParser("b")
    got = p.feed(part(b"first", "b", length=False) + part(b"second", "b"))
    assert got == [b"first", b"second"]


def test_junk_before_the_first_boundary_is_skipped():
    p = MjpegParser()
    assert p.feed(b"HTTP noise\r\n" + part(b"jpeg")) == [b"jpeg"]


def test_an_unfinished_part_waits():
    p = MjpegParser()
    data = part(b"0123456789")
    assert p.feed(data[:-6]) == []
    assert p.feed(data[-6:]) == [b"0123456789"]


def test_a_bad_length_falls_back_to_the_boundary():
    p = MjpegParser()
    raw = b"--cwframe\r\nContent-Length: lots\r\n\r\nbody\r\n--cwframe\r\n"
    assert p.feed(raw) == [b"body"]
