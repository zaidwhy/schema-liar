"""The coverage run: what an interruption leaves behind, and which values it offers."""
import json
import subprocess

import engines
import pytest
import shape_coverage as sc

SCHEMAS = [{"type": "integer", "minimum": n} for n in range(2, 9)] + [{"type": "array", "minItems": 3}]


class Stub:
    """Lets every text through that is as long as asked for, and dies after a number of schemas."""
    name, version = "stub", "1"

    def __init__(self, dies_after=None):
        self.left, self.built = dies_after, 0

    def build(self, schema):
        if self.left is not None and self.built == self.left:
            raise KeyboardInterrupt
        self.built += 1
        return lambda text: len(text) % 2 == 0


def measured(engine, path):
    parts = sc.Parts(path)
    rows, columns = sc.run([engine], ((schema, sc.pool(schema, [])) for schema in SCHEMAS), [], parts)
    return sc.as_json(rows, columns)


@pytest.fixture(autouse=True)
def small_batches(monkeypatch):
    monkeypatch.setattr(sc, "BATCH", 3)


@pytest.mark.parametrize("torn", [b"", b'["abc", [{"thr', b'["abc", []]'])
def test_an_interrupted_run_resumes_and_writes_the_same_bytes(tmp_path, torn):
    whole = measured(Stub(), tmp_path / "whole")
    path = tmp_path / "parts"
    with pytest.raises(KeyboardInterrupt):
        measured(Stub(dies_after=5), path)      # in the second batch of three
    with path.open("ab") as file:
        file.write(torn)                        # what a kill in the middle of a write leaves
    second = Stub()
    assert measured(second, path) == whole
    assert second.built == len(SCHEMAS) - 3, "only the first batch was finished"
    third = Stub()
    assert measured(third, path) == whole and third.built == 0


def test_answers_of_another_version_are_not_reused(tmp_path):
    measured(Stub(), tmp_path / "parts")
    newer = Stub()
    newer.version = "2"
    measured(newer, tmp_path / "parts")
    assert newer.built == len(SCHEMAS)


def batched(monkeypatch, slow):
    asked = []

    def run_xgrammar(python, requests, seconds):
        asked.append(len(requests))
        if any(schema in slow for schema, _ in requests):
            raise subprocess.TimeoutExpired("xgrammar", seconds)
        return {"schemas": {json.dumps(schema): {"accept": texts[:1], "reject": texts[1:]} for schema, texts in requests}}

    monkeypatch.setattr(engines, "run_xgrammar", run_xgrammar)
    engine = sc.Batched.__new__(sc.Batched)
    engine.python, engine.seconds, engine.version = "python", 1, "1"
    return engine, asked


def test_a_batch_that_times_out_is_asked_in_halves(monkeypatch):
    requests = [(schema, ["1", "2"]) for schema in SCHEMAS]
    engine, asked = batched(monkeypatch, slow=[SCHEMAS[5]])
    found = engine.ask_all(requests)
    assert [answer.get("accept", "timeout") for answer in found] == [{"1"}] * 5 + ["timeout"] + [{"1"}] * 2
    assert asked == [8, 4, 4, 2, 1, 1, 2]


def test_lists_are_offered_with_every_type_in_every_place():
    offered = sc.lists_near({"type": "array", "minItems": 3}, {})
    for element in (True, False, None, [], {}, 1, "x", 2.5):
        assert any(value == [element] * 2 and type(value[0]) is type(element) for value in offered), element
        for place in range(3):
            assert any(len(value) == 3 and value[place] == element and type(value[place]) is type(element) for value in offered)


@pytest.mark.parametrize("value", [0, 12, -2.5, 1e25, "a/b\u00e9\u2028\"\\", True, None, [], {}, [1, [True, {"k/": "\u00e9"}]], {"a": 1, "b": [None]}])
def test_every_way_of_writing_a_value_still_means_that_value(value):
    written = sc.texts(value)
    assert [json.loads(text) for text in written] == [value] * len(written)
    assert not any(isinstance(json.loads(text), bool) != isinstance(value, bool) for text in written)


def test_valid_values_the_engine_cannot_write_are_recorded():
    schema = {"enum": [True, 12]}
    pool = sc.pool(schema, [])
    cell = sc.summary(schema, pool, {"accept": {"12"}, "broke": {"True"}})
    assert cell["lost"] == [1, True]
    assert cell["not_json"] == "True"
