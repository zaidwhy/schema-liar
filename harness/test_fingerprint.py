import json

import pytest

import engines
import fingerprint
from matrix import renderings

MATRIX = json.loads(fingerprint.MATRIX.read_text(encoding="utf-8"))


def test_every_engine_has_its_own_signature_and_none_passes_the_control():
    signatures = fingerprint.signatures(MATRIX)
    assert len(set(signatures.values())) == len(signatures) == 5
    assert not any(control for control, *_ in signatures.values())


@pytest.mark.parametrize("adapter", [engines.OutlinesCore, engines.LMFormatEnforcer, engines.LLGuidance, engines.LlamaCpp],
                         ids=lambda adapter: adapter.name)
def test_the_signature_is_what_the_engine_itself_does(adapter):
    engine = adapter()
    answers = [any(map(engine.build(schema), renderings(value))) for schema, value in (fingerprint.CONTROL, *fingerprint.PROBES)]
    assert tuple(answers) == fingerprint.signatures(MATRIX)[engine.name]


def test_a_value_the_matrix_has_no_plain_answer_for_is_an_error():
    with pytest.raises(LookupError):
        fingerprint.written_by(MATRIX, {"type": "integer", "minimum": 3}, 987654)
