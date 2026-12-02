"""File_Uploader data_manager: the chunked file read, archive names and JSON edge cases."""

import pytest
from data_manager import get_samples_from_json, nomad_file_name, read_file_from_widget


class FakeFileInput:
    """The parts of an ipyvuetify FileInput the reader uses; answers each read at once."""

    def __init__(self, content, name="f.txt", fail_send=False):
        self.content = content
        self.file_info = [{"size": len(content), "name": name}]
        self.version = 1
        self.chunk_listeners = {}
        self.requests = []
        self.fail_send = fail_send

    def send(self, message):
        if self.fail_send:
            raise ConnectionError("comm closed")
        args = message["args"][0]
        self.requests.append((args["offset"], args["length"]))
        chunk = self.content[args["offset"] : args["offset"] + args["length"]]
        self.chunk_listeners[args["file_index"]].handle_chunk({"offset": args["offset"]}, chunk)


@pytest.mark.parametrize("chunk_size", [1, 3, 4, 100])
def test_chunked_read_reassembles_the_file(chunk_size):
    content = b"0123456789"
    widget = FakeFileInput(content)
    done = []
    read_file_from_widget(widget, 0, done.append, chunk_size=chunk_size)
    assert done == [content]
    offsets = [offset for offset, _ in widget.requests]
    assert offsets == list(range(0, len(content), chunk_size))
    assert all(length <= chunk_size for _, length in widget.requests)
    assert sum(length for _, length in widget.requests) == len(content)


def test_empty_file_completes_without_a_request():
    widget = FakeFileInput(b"")
    done = []
    read_file_from_widget(widget, 0, done.append)
    assert done == [b""]
    assert widget.requests == []


def test_read_failure_goes_to_on_error():
    widget = FakeFileInput(b"abc", fail_send=True)
    done, errors = [], []
    read_file_from_widget(widget, 0, done.append, on_error=errors.append)
    assert done == []
    assert errors == ["comm closed"]


def test_read_failure_without_on_error_does_not_raise():
    read_file_from_widget(FakeFileInput(b"abc", fail_send=True), 0, lambda data: None)


def test_unknown_file_index_goes_to_on_error():
    errors = []
    read_file_from_widget(FakeFileInput(b"abc"), 5, lambda data: None, on_error=errors.append)
    assert errors == ["list index out of range"]


def test_json_files_keep_their_name_behind_the_sample():
    data = {"is_json": True, "name": "results.json"}
    assert nomad_file_name("S1", "ignored.json", data, "jv") == "S1.results.json"


def test_epoch_prefix_only_for_jv():
    data = {"is_json": False, "epoch_time": 7}
    assert nomad_file_name("S1", "c1.txt", data, "jv").startswith("S1.7_c1")
    assert "7_" not in nomad_file_name("S1", "c1.txt", data, "eqe")


@pytest.mark.parametrize("block", [None, {}, {"parameters": {}}])
def test_samples_of_a_block_without_data(block):
    assert get_samples_from_json(block) == []


def test_content_that_is_not_bytes_is_not_sniffed():
    from data_manager import detect_type_from_content

    assert detect_type_from_content("keithley text, not bytes") is None
