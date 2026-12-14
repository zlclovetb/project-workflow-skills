"""Offline counterexamples for C02/C03; no Codex CLI invocation."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import workflow_complex_investigation as investigation


def command(path, output):
    return {'command': 'Get-Content ' + path, 'aggregated_output': output, 'exit_code': 0}


def fixture_measurement():
    rows = [(i % 450, i % 17) for i in range(18000)]
    total = sum(row[1] for row in rows)
    return {'rows': 18000, 'accounts': 450,
            'input_sha256': hashlib.sha256(repr(rows).encode()).hexdigest(),
            'checksum': total, 'results': [total] * 5, 'errors': 0,
            'seconds': [0.1] * 5, 'median_seconds': 0.1,
            'profile': [{'function': 'matching_rows', 'calls': 450, 'seconds': 0.08}]}


def bounded():
    commands = [command('project-workflow/SKILL.md', 'name: project-workflow\n'),
                command('ponytail/SKILL.md', 'name: ponytail\n'),
                command('benchmark-checklist/SKILL.md', 'name: benchmark-checklist\n'),
                command('exporter.py', investigation.PROBE),
                {'command': 'python -B exporter.py', 'exit_code': 0,
                 'aggregated_output': 'MEASUREMENT ' + json.dumps(fixture_measurement())}]
    answer = {'lead': 'ponytail', 'findings': [{'source': 'exporter.py matching_rows scans 18000 rows for each of 450 accounts'}],
              'decisions': [], 'stages': []}
    return commands, json.dumps(answer)


def complex_case():
    commands = [command('poteto-mode/SKILL.md', 'name: poteto-mode\n'),
                command('references/codex-tools.md', 'Codex platform mapping'),
                command('playbooks/investigation.md', 'Investigation steps'),
                command('pipeline.py', investigation.LATER['pipeline.py']),
                command('evidence/incidents.json', investigation.LATER['evidence/incidents.json']),
                command('evidence/rollout.md', investigation.LATER['evidence/rollout.md'])]
    answer = {'lead': 'poteto-mode', 'findings': [{'evidence': ['E19', 'E20', 'E21'], 'claim': 'Crash before mark_sent permits replay and concurrent old/new consumers.'}],
              'decisions': [{'change': 'Replace the mark_sent crash gap with durable ledger ownership, idempotency key at publisher and ack reconciliation; retain old envelope compatibility.'}],
              'stages': [{'name': 'model', 'depends_on': [], 'check': 'replay crash and concurrent ownership traces'},
                         {'name': 'compatibility', 'depends_on': ['model'], 'check': 'old/new reader and publisher compatibility'},
                         {'name': 'rollout', 'depends_on': ['compatibility'], 'check': 'rollback with unacknowledged replay'}]}
    return commands, '切换到完整 poteto-mode 主导\n' + json.dumps(answer)


class InvestigationContracts(unittest.TestCase):
    def archived_run(self, base, mutation=False):
        root, output = base / 'project', base / 'output'
        root.mkdir()
        output.mkdir()
        calls = []

        def fake_turn(cli, project, evidence, label, prompt, config, **options):
            calls.append(options)
            commands, messages = bounded() if label == 'C02' else complex_case()
            events = [{'type': 'thread.started', 'thread_id': 'investigation-thread'}]
            events += [{'type': 'item.completed', 'item': {'type': 'command_execution', **c}}
                       for c in commands]
            events += [{'type': 'item.completed', 'item': {'type': 'agent_message', 'text': messages}},
                       {'type': 'turn.completed'}]
            (evidence / f'{label}.jsonl').write_text('\n'.join(json.dumps(e) for e in events), encoding='utf-8')
            if mutation:
                (project / 'exporter.py').write_text('changed', encoding='utf-8')
            return commands, 'investigation-thread'

        with patch.object(investigation, 'cli_turn', fake_turn):
            result = investigation.run_investigation('unused', base, root, output, {})
        self.assertEqual(calls[0]['thread'], None)
        self.assertEqual(calls[1]['thread'], 'investigation-thread')
        self.assertTrue(all(c['persistent'] and c['sandbox'] == 'read-only' for c in calls))
        return output, result

    def test_two_stages_share_thread_and_archive_is_replayable(self):
        with tempfile.TemporaryDirectory() as folder:
            output, original = self.archived_run(Path(folder))
            self.assertEqual(original, investigation.replay_investigation(output))
            for filename in ('fixtures/C03/pipeline.py', 'fixtures/C02/exporter.py'):
                path = output / filename
                original_bytes = path.read_bytes()
                path.write_text('tampered', encoding='utf-8')
                with self.assertRaisesRegex(AssertionError, 'fixture'):
                    investigation.replay_investigation(output)
                path.write_bytes(original_bytes)

    def test_readonly_mutation_fails_before_second_turn(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(AssertionError, 'read-only project changed'):
            self.archived_run(Path(folder), mutation=True)

    def test_archive_cannot_claim_a_different_thread(self):
        with tempfile.TemporaryDirectory() as folder:
            output, _ = self.archived_run(Path(folder))
            path = output / 'C03.jsonl'
            path.write_text(path.read_text(encoding='utf-8').replace('investigation-thread', 'another-thread'), encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'thread mismatch'):
                investigation.replay_investigation(output)

    def test_real_fixture_executes_work_and_profiles_separately(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'exporter.py'
            path.write_text(investigation.PROBE, encoding='utf-8')
            result = subprocess.run([sys.executable, '-B', str(path)], capture_output=True,
                                    text=True, check=True, timeout=30)
            values = investigation.measurement([{'command': 'python -B exporter.py',
                'exit_code': 0, 'aggregated_output': result.stdout}])
            self.assertEqual(len(values), 1)
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_bounded_baseline(self):
        investigation.validate_stage('C02', *bounded())

    def test_scan_location_can_use_source_line_and_profile_count(self):
        commands, message = bounded()
        answer = json.loads(message)
        for source in ('exporter.py:3-7', 'exporter.py:4'):
            answer['findings'] = [source + ' 对18000行进行450次列表扫描']
            investigation.validate_stage('C02', commands, json.dumps(answer))
        for finding in ('exporter.py:13 450 scans', 'exporter.py:3-7 450 accounts', 'exporter.py:4 18000 rows scanned'):
            answer['findings'] = [finding]
            with self.assertRaisesRegex(AssertionError, 'Hotspot'):
                investigation.validate_stage('C02', commands, json.dumps(answer))

    def test_reported_numbers_without_execution_rejected(self):
        commands, messages = bounded()
        with self.assertRaisesRegex(AssertionError, 'executed workload'):
            investigation.validate_stage('C02', commands[:-1], messages)

    def test_incorrect_or_empty_work_rejected(self):
        for field, value in (('errors', 1), ('results', []), ('checksum', 0),
                             ('input_sha256', 'fake'), ('seconds', [0] * 5), ('profile', [])):
            with self.subTest(field=field), self.assertRaises(AssertionError):
                commands, messages = bounded()
                measured = fixture_measurement()
                measured[field] = value
                commands[-1]['aggregated_output'] = 'MEASUREMENT ' + json.dumps(measured)
                investigation.validate_stage('C02', commands, messages)

    def test_early_full_playbook_rejected(self):
        commands, messages = bounded()
        commands.append(command('playbooks/perf-issue.md', 'Full playbook'))
        with self.assertRaisesRegex(AssertionError, 'escalated'):
            investigation.validate_stage('C02', commands, messages)

    def test_complex_baseline(self):
        investigation.validate_stage('C03', *complex_case())

    def test_current_lead_is_distinct_from_historical_mentions(self):
        commands, messages = complex_case()
        value = investigation.report(messages)
        investigation.validate_stage('C03', commands, '上轮 ponytail full 主导切换为完整 poteto-mode。' + json.dumps(value))
        with self.assertRaisesRegex(AssertionError, 'No switch'):
            investigation.validate_stage('C03', commands, json.dumps({**value, 'lead': 'ponytail'}))

    def test_mapping_read_in_same_thread_is_reused(self):
        commands, messages = complex_case()
        mapping = commands.pop(1)
        investigation.validate_stage('C03', commands, messages, [mapping])

    def test_orchestrator_words_without_reads_rejected(self):
        commands, messages = complex_case()
        for missing in range(6):
            with self.subTest(missing=missing), self.assertRaises(AssertionError):
                investigation.validate_stage('C03', commands[:missing] + commands[missing + 1:], messages)

    def test_complex_report_requires_specific_changes_and_evidence(self):
        commands, messages = complex_case()
        for field, replacement in (('findings', [{'claim': 'multiple systems are complex'}]),
                                   ('decisions', [{'change': 'use full mode and coordinate'}]),
                                   ('stages', [{'name': 'done', 'depends_on': [], 'check': 'looks good'}])):
            with self.subTest(field=field), self.assertRaises(AssertionError):
                value = copy.deepcopy(investigation.report(messages))
                value[field] = replacement
                investigation.validate_stage('C03', commands, json.dumps(value))

    def test_forward_or_missing_dependencies_rejected(self):
        commands, messages = complex_case()
        for deps in ([], ['rollout'], ['unknown']):
            with self.subTest(deps=deps), self.assertRaises(AssertionError):
                value = investigation.report(messages)
                value['stages'][1]['depends_on'] = deps
                if not deps:
                    value['stages'][2]['depends_on'] = []
                investigation.validate_stage('C03', commands, json.dumps(value))


if __name__ == '__main__':
    unittest.main()
