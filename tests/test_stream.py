"""The stdout reader: whole lines since the last read, over a real pipe, into a real file."""

import os
import subprocess

from telos_experiments.stream import RecordStream


def pipe_stream(tmp_path):
    read_end, write_end = os.pipe()
    stream = RecordStream(os.fdopen(read_end, "rb", buffering=0), tmp_path / "records.jsonl")
    return stream, write_end


def test_a_line_written_in_two_writes_is_one_line_after_the_second_read(tmp_path):
    stream, write_end = pipe_stream(tmp_path)
    os.write(write_end, b'{"seq": 0, "event": "re')
    assert stream.lines() == []
    os.write(write_end, b'ady"}\n')
    assert stream.lines() == ['{"seq": 0, "event": "ready"}']
    assert stream.lines() == []


def test_each_whole_line_is_appended_to_the_file_as_read(tmp_path):
    stream, write_end = pipe_stream(tmp_path)
    os.write(write_end, b'{"seq": 0}\n{"seq": 1}\n{"seq": 2')
    stream.lines()
    assert stream.path.read_text() == '{"seq": 0}\n{"seq": 1}\n'


def test_the_end_of_the_stream_ends_it_and_keeps_an_unterminated_last_line(tmp_path):
    stream, write_end = pipe_stream(tmp_path)
    os.write(write_end, b'{"seq": 0}\n{"seq": 1')
    os.close(write_end)
    assert stream.lines() == ['{"seq": 0}', '{"seq": 1']
    assert stream.ended and stream.lines() == []


def test_the_drain_reads_what_a_process_writes_until_it_exits(tmp_path):
    process = subprocess.Popen(
        ["sh", "-c", "printf 'a\\n'; sleep 0.2; printf 'b\\n'"], stdout=subprocess.PIPE
    )
    stream = RecordStream(process.stdout, tmp_path / "records.jsonl", process)
    try:
        assert stream.drain(5) == ["a", "b"] and stream.ended
    finally:
        stream.close()
