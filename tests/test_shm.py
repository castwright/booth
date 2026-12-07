"""Reading the engine's shared-memory frame file: the seqlock, torn copies, the heartbeat."""

import os
import struct

import pytest

from castwright_booth.preview import bgra_image
from castwright_booth.shm import STALE_MS, ShmError, ShmReader
from conftest import ShmWriter

RED = b"\x00\x00\xff\xff"  # BGRA
BLUE = b"\xff\x00\x00\xff"
GREEN = b"\x00\xff\x00\xff"


def first_byte(slot, _w, _h):
    return bytes(slot[:4])


@pytest.fixture
def writer(tmp_path):
    w = ShmWriter(tmp_path / "castwright-1-program-8x4.cwbf", 8, 4)
    yield w
    w.close()


@pytest.fixture
def reader(writer):
    r = ShmReader(writer.path)
    r.open()
    yield r
    r.close()


def test_the_header_gives_the_size(reader):
    assert (reader.width, reader.height, reader.frame_bytes) == (8, 4, 128)


def test_no_frame_until_the_first_is_published(writer, reader):
    assert reader.read(first_byte) is None
    writer.publish(RED)
    assert reader.read(first_byte) == RED
    assert reader.seq == 1


def test_each_frame_is_read_once_from_its_slot(writer, reader):
    writer.publish(RED)
    assert reader.read(first_byte) == RED
    assert reader.read(first_byte) is None  # nothing new
    writer.publish(BLUE)  # seq 2, slot 0
    writer.publish(GREEN)  # seq 3, slot 1: the reader skips straight to it
    assert reader.read(first_byte) == GREEN
    assert reader.seq == 3


def test_a_torn_copy_is_thrown_away_and_read_again(writer, reader):
    writer.publish(RED)  # seq 1 in slot 1
    calls = []

    def copy_while_the_writer_laps(slot, w, h):
        calls.append(bytes(slot[:4]))
        if len(calls) == 1:
            # The writer finishes frame 2 and starts on frame 3, in the slot being copied.
            writer.publish(BLUE)
            writer.fill(1, GREEN)
            writer.set_seq(3)
        return bytes(slot[:4])

    assert reader.read(copy_while_the_writer_laps) == GREEN
    assert reader.torn == 1
    assert reader.seq == 3
    assert len(calls) == 2


def test_the_writer_finishing_the_other_slot_is_not_a_tear(writer, reader):
    writer.publish(RED)

    def copy_then_one_more(slot, w, h):
        out = bytes(slot[:4])
        writer.publish(BLUE)  # seq 2 goes in the other slot: the copy is still frame 1
        return out

    assert reader.read(copy_then_one_more) == RED
    assert reader.torn == 0


def test_a_writer_that_always_laps_gives_nothing_this_time(writer, reader):
    writer.publish(RED)

    def lap(slot, w, h):
        writer.set_seq(writer.seq + 2)
        return b"torn"

    assert reader.read(lap) is None
    assert reader.torn == 3
    assert reader.seq == 0  # the next read tries again


def test_the_heartbeat_age_says_when_the_engine_stopped(writer):
    now = [1_000_000]
    r = ShmReader(writer.path, clock=lambda: now[0])
    r.open()
    writer.beat(now[0] - 500)
    assert r.heartbeat_age_ms() == 500
    assert not r.stale()
    writer.beat(now[0] - STALE_MS - 1)
    assert r.stale()
    r.close()


def test_a_deleted_file_is_stale(writer, reader):
    assert not reader.stale()
    os.unlink(writer.path)
    assert reader.stale()


def test_missing_short_and_foreign_files_are_refused(tmp_path):
    with pytest.raises(ShmError):
        ShmReader(str(tmp_path / "gone.cwbf")).open()
    short = tmp_path / "short.cwbf"
    short.write_bytes(b"CWBF")
    with pytest.raises(ShmError):
        ShmReader(str(short)).open()
    other = tmp_path / "other.cwbf"
    other.write_bytes(b"NOPE" + bytes(60) + bytes(256))
    with pytest.raises(ShmError):
        ShmReader(str(other)).open()
    cut = tmp_path / "cut.cwbf"
    cut.write_bytes(struct.pack("<4sIII", b"CWBF", 1, 8, 4) + bytes(48) + bytes(100))
    with pytest.raises(ShmError):
        ShmReader(str(cut)).open()


def test_frames_copy_into_a_qimage_with_the_right_colours(writer, reader):
    writer.publish(b"\x10\x20\x30\xff")
    img = reader.read(bgra_image)
    assert (img.width(), img.height()) == (8, 4)
    assert img.pixelColor(3, 2).name() == "#302010"
    # The copy is the image's own: the next frame doesn't change it.
    writer.publish(RED)
    writer.publish(BLUE)
    assert img.pixelColor(3, 2).name() == "#302010"


def test_close_lets_the_file_go(writer, reader):
    reader.close()
    assert not reader.is_open
    assert reader.read(first_byte) is None
