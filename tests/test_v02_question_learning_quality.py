"""QUESTION can distinguish old evidence from another testable condition."""
from dataclasses import replace

import pytest

from relay_v02.action_learning import (
    ActionExperiment,
    ActionPrediction,
    ActionProbe,
    ActionWitness,
    OutcomeWitness,
)
from relay_v02.memory import _KNOWN_QUERY, _probe_query_values, memory
from relay_v02.plugins import Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult
from test_v02_action_learning_memory import SCOPE, register


@pytest.mark.parametrize('actual', [3, 2, None])
def test_exact_inventory_evidence_is_only_a_priority_hint(tmp_path, actual):
    with memory(tmp_path, 'self', seed={}) as mem:
        plan, ref = register(mem)
        witness = ActionWitness(SCOPE, 5, 6, 7, 1, actual) if actual is not None else None
        result = mem.verify_action_experiment(plan, ref, witness, reason='OBSERVED_PICKUP' if witness else 'UNCONFIRMED')
        probe = plan.probe
        changed = (replace(probe, before=2), replace(probe, subject='carrot'),
                   replace(probe, target='target:another'), replace(probe, operation='CRAFT'),
                   replace(probe, scope=(*SCOPE[:2], 2, SCOPE[3])),
                   replace(probe, scope=(*SCOPE[:3], ('the_nether', 1))))
        expected = frozenset({probe} if witness else ())
        assert mem.known_action_probes((probe, *changed)) == expected
        query = mem._db.execute('EXPLAIN QUERY PLAN ' + _KNOWN_QUERY, _probe_query_values(probe)).fetchall()
        assert any('SEARCH' in row[3] and 'known_action_exact' in row[3] for row in query)
        # A historical observed result doesn't preclude explicitly rechecking a
        # condition and recording a contradictory later result.
        newer = replace(plan, question_id='question:newer', input_sequence=10)
        source = QuestionInput(Ref(*SCOPE[:2], 'think:newer', newer.question_id), 'goal', 1,
                               10, '{}', action_refs=(('act:1', probe),))
        mem.register_question(QuestionResult(source, 'もう一度？', (Hypothesis('増加', '観測'),),
                                             action_prediction=plan.prediction))
        assert [item.question_id for item in mem.pending_action_experiments(probe)] == [newer.question_id]
        second = mem.verify_action_experiment(newer, Ref(*SCOPE[:2], 'run:newer', 'request:newer'),
                                              ActionWitness(SCOPE, 11, 12, 13, 1, 2), reason='OBSERVED_PICKUP')
        assert second['status'] == 'REFUTED'
        assert mem.known_action_probes((probe, *changed)) == frozenset({probe})
        assert mem.inspect(result['question_id'])['payload']['result']['hypotheses'][0]['status'] == result['status']
        mem.commit()
    with memory(tmp_path, 'self') as mem:
        assert mem.known_action_probes((probe, *changed)) == frozenset({probe})


def test_dig_removal_does_not_answer_a_move_question(tmp_path):
    cell = (0, 64, 1)
    dig = ActionProbe('DIG', 'old-dig-token', 'stone', 0, SCOPE, 'ACTION_OBSERVED_OUTCOME', cell)
    walk = ActionProbe('MOVE', 'walk-token', 'route', 0, SCOPE, 'ACTION_OBSERVED_OUTCOME',
                       cell, 'old-route-basis', (1, 0))
    with memory(tmp_path, 'self', seed={}) as mem:
        source = QuestionInput(Ref(*SCOPE[:2], 'q1', 'question-one'), 'goal', 1, 4, '{}',
                               action_refs=(('act:1', dig),))
        prediction = ActionPrediction(0, dig, 1)
        mem.register_question(QuestionResult(source, '掘れる？', (Hypothesis('掘れる', '除去'),),
                                             action_prediction=prediction))
        plan = ActionExperiment(source.ref.request_id, 4, prediction)
        observed = mem.verify_action_experiment(plan, Ref(*SCOPE[:2], 'a1', 'action-one'),
                                                OutcomeWitness(SCOPE, 5, 6, 1), reason='OBSERVED_BLOCK_REMOVAL')
        assert observed['status'] == 'SUPPORTED'
        renewed = replace(dig, target='renewed-dig-token')
        changed_cell = replace(dig, cell=(2, 64, 1))
        changed_material = replace(dig, subject='granite')
        assert mem.known_action_probes((renewed, changed_cell, changed_material, walk)) == frozenset({renewed})
        source = replace(source, ref=Ref(*SCOPE[:2], 'q2', 'question-two'), input_sequence=7,
                         action_refs=(('act:1', walk),))
        prediction = ActionPrediction(0, walk, 1)
        mem.register_question(QuestionResult(source, '通れる？', (Hypothesis('通れる', '到着'),),
                                             action_prediction=prediction))
        plan = ActionExperiment(source.ref.request_id, 7, prediction)
        result = mem.verify_action_experiment(plan, Ref(*SCOPE[:2], 'a2', 'action-two'),
                                              OutcomeWitness(SCOPE, 8, 9, 0), reason='DESTINATION_BLOCKED')
        assert result['status'] == 'REFUTED'
        newer_basis = replace(walk, basis='new-route-basis')
        another_heading = replace(walk, heading=(0, 1))
        assert mem.known_action_probes((renewed, walk, newer_basis, another_heading)) == frozenset({renewed, walk})
