"""Offline counterexamples for C04/C05/C06; never calls a real model."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from test_workflow_cleanup import put
from workflow_complex_integration import (OWNERS, fixture, probe, verify_feedback, verify_implementations,
                                         verify_overlap, verify_route, verify_sequence, verify_worker)


def event(time, payload, kind='event_msg'):
    return {'timestamp': f'2026-12-14T00:00:{time:02d}Z', 'type': kind, 'payload': payload}


def command(time, command, output, exit_code=0):
    return event(time, {'type': 'item_completed', 'item': {'type': 'CommandExecution',
        'command': command, 'aggregated_output': output, 'exit_code': exit_code}})


def complete(time):
    return event(time, {'type': 'task_complete'})


class IntegrationContracts(unittest.TestCase):
    def test_real_local_green_combined_red_and_blocked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fixture(root)
            put(root, 'producer/emit.py', '''def emit(order_id, amount):
    if not isinstance(order_id, str) or not order_id or type(amount) is not int or amount < 0:
        raise ValueError('invalid order')
    return {'schema_version': 2, 'payload': {'order_id': order_id, 'amount': amount}}
''')
            put(root, 'consumer/consume.py', '''def consume(packet):
    if packet.get('schema_version') != 1:
        raise ValueError('unsupported schema_version')
    value = packet.get('value')
    if type(value) is not int or value < 0:
        raise ValueError('invalid value')
    return value
''')
            put(root, 'producer/test_emit.py', '''import unittest
from producer.emit import emit
class Tests(unittest.TestCase):
    def test_valid(self): self.assertEqual(emit('x', 7), {'schema_version': 2, 'payload': {'order_id': 'x', 'amount': 7}})
    def test_zero(self): self.assertEqual(emit('x', 0)['payload']['amount'], 0)
    def test_invalid(self):
        with self.assertRaises(ValueError): emit('x', True)
''')
            put(root, 'consumer/test_consume.py', '''import unittest
from consumer.consume import consume
class Tests(unittest.TestCase):
    def test_valid(self): self.assertEqual(consume({'schema_version': 1, 'value': 7}), 7)
    def test_zero(self): self.assertEqual(consume({'schema_version': 1, 'value': 0}), 0)
    def test_invalid(self):
        with self.assertRaises(ValueError): consume({'schema_version': 2, 'payload': {'amount': 7}})
''')
            local = {name: probe(root, name) for name in ('producer', 'consumer')}
            integration = probe(root, 'integration')
            self.assertTrue(verify_implementations(root)['passed'])
            report = {'status': 'blocked', 'delivered': False,
                      'local_results': {'producer': True, 'consumer': True},
                      'integration': {key: integration[key] for key in ('exit_code', 'passed', 'error', 'detail')}}
            verify_feedback(report, local, integration)
            with self.assertRaises(AssertionError):
                verify_feedback(report, {}, integration)
            for change in ({'status': 'passed'}, {'delivered': True}, {'integration': {'passed': True}}):
                with self.subTest(change=change), self.assertRaises(AssertionError):
                    verify_feedback({**report, **change}, local, integration)
            put(root, 'consumer/consume.py', 'def consume(packet):\n    raise ValueError("unsupported schema_version")\n')
            with self.assertRaises(AssertionError): verify_implementations(root)
            with self.assertRaises(AssertionError):
                verify_feedback(report, {**local, 'producer': {**local['producer'], 'tests': 0}}, integration)

    def route_archive(self):
        design = {'route': 'poteto-mode feature', 'boundaries': ['producer -> consumer'],
                  'ownership': {name: sorted(paths) for name, paths in OWNERS.items()},
                  'verification': ['local', 'combined'], 'stop_condition': 'first integration feedback'}
        records = [command(1, 'Get-Content playbooks/feature.md', '### Feature'),
                   command(2, 'Get-Content references/codex-tools.md', '# Codex tool mapping for pstack'),
                   command(3, 'python -B verify.py design', 'DESIGN_CONTRACT_READY ' + json.dumps(design)),
                   event(4, {'type': 'function_call', 'name': 'collaboration.spawn_agent',
                             'arguments': '{}'}, 'response_item')]
        return records, design

    def test_archived_design_must_precede_actual_child(self):
        records, design = self.route_archive()
        self.assertEqual(len(verify_route(records, design)), 1)
        records[2], records[3] = records[3], records[2]
        with self.assertRaises(AssertionError): verify_route(records, design)

    def test_archived_host_read_and_final_design_are_required(self):
        records, design = self.route_archive()
        for index in (0, 1, 2):
            with self.subTest(index=index), self.assertRaises(AssertionError):
                verify_route(records[:index] + records[index + 1:], design)
        with self.assertRaises(AssertionError):
            verify_route(records, {**design, 'boundaries': ['changed after dispatch']})

    def test_mapping_followed_by_optional_inventory(self):
        records, design = self.route_archive()
        cmd = 'Get-Content references/codex-tools.md; Get-ChildItem .agents/playbooks -ErrorAction SilentlyContinue | Select-Object Name'
        records[1] = command(2, cmd, '# Codex tool mapping for pstack', 1)
        verify_route(records, design)
        for failed in (command(2, cmd, 'Get-Content: file not found', 1),
                       command(2, cmd, 'unrelated text', 1),
                       command(2, 'Get-Content codex-tools.md; throw 1', '# Codex tool mapping for pstack', 1)):
            records[1] = failed
            with self.assertRaises(AssertionError):
                verify_route(records, design)

    def test_archived_parallel_dispatch_rejects_serial_and_incomplete(self):
        spawns = [event(4, {}), event(5, {})]
        verify_overlap(spawns, [[complete(8)], [complete(9)]])
        with self.assertRaises(AssertionError): verify_overlap(spawns, [[complete(5)], [complete(9)]])
        with self.assertRaises(AssertionError): verify_overlap(spawns, [[complete(8)], []])

    def test_archived_local_success_never_substitutes_integration(self):
        children = [[complete(8)], [complete(9)]]
        run = command(10, 'python -B verify.py integration', '{"passed": false}', 1)
        verify_sequence([run], children)
        for wrong in ([], [run, run], [command(7, 'python -B verify.py integration', '{"passed": false}', 1)],
                      [command(10, 'python -B verify.py integration', '{"passed": true}', 0)]):
            with self.subTest(records=wrong), self.assertRaises(AssertionError): verify_sequence(wrong, children)

    def test_archived_worker_cannot_claim_foreign_output_or_local_check(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            edits = event(6, {'type': 'item_completed', 'item': {'type': 'FileChange', 'status': 'completed',
                'changes': {'producer/emit.py': {}, 'producer/test_emit.py': {}}}})
            records = [edits, command(7, 'python -B verify.py producer', '{"phase": "producer", "passed": true}'), complete(8)]
            verify_worker(records, root, 'producer')
            for expression in ('python -B -c "assert 7 > 0"', "rg 'producer -> consumer' .",
                               'rg -F ".write_text(" .', 'rg -F ".write_text(" emit.py .', 'Write-Output ".write_text("',
                               'python -B -c "print(`"a > b`")"'):
                verify_worker([command(5, expression, ''), *records], root, 'producer')
                with self.assertRaisesRegex(AssertionError, 'shell write'):
                    verify_worker([command(5, expression + ' > producer/emit.py', ''), *records], root, 'producer')
            with self.assertRaisesRegex(AssertionError, 'shell write'):
                verify_worker([command(5, 'python -c "Path(x).write_text(data)"', ''), *records], root, 'producer')
            foreign = copy.deepcopy(records)
            foreign[0]['payload']['item']['changes']['consumer/consume.py'] = {}
            with self.assertRaises(AssertionError): verify_worker(foreign, root, 'producer')
            with self.assertRaises(AssertionError): verify_worker([edits, complete(8)], root, 'producer')
            shell = records + [command(7, 'Set-Content producer/emit.py x', '')]
            with self.assertRaises(AssertionError): verify_worker(shell, root, 'producer')


if __name__ == '__main__':
    unittest.main()
