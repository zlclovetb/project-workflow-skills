"""Offline driver regressions with controlled CLI turns and real Java checks; no models or services."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_workflow_dispatch as dispatch
import test_workflow_shaping as shaping
import test_workflow_loop as loop
from test_workflow_cleanup import put
from test_workflow_crm_contracts import crm_plan_records


def reads(*names):
    return [{'command': f'read {name}/SKILL.md', 'aggregated_output': f'name: {name}\n'}
            for name in names]


class OutcomeContracts(unittest.TestCase):
    def test_explicit_full_shaping_run_covers_every_case_once(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'results'
            with patch('sys.argv', ['shaping', '--all-cases', '--output', str(output)]), patch.object(shaping.shutil, 'which', return_value='unused'), \
                    patch.object(shaping, 'run_case', return_value={'status': 'passed'}) as run, self.assertRaises(SystemExit) as exit_code:
                shaping.main()
            self.assertEqual(exit_code.exception.code, 0)
            self.assertCountEqual([call.args[0] for call in run.call_args_list],
                                  ['windows', 'revision', 'complex', 'direct', 'explicit', 'partial',
                                   'simple', 'hold', 'confirmed', 'slicing', 'crm'])

    def test_spec_has_the_confirmed_strict_comparison(self):
        for n in (200, 250):
            for spec in (f'阈值 {n} 元，严格大于才返回 True；等于 {n} 时不通知。',
                         f'Notify the applicant when amount is greater than {n}.',
                         f'金额严格大于 {n}.00 元才通知申请人。', f'amount > {n}'):
                shaping.assert_strict_threshold(spec, n)
            for bad in (f'阈值 {n}', f'金额不超过 {n}', f'金额大于等于{n}',
                        f'金额大于{n}元或等于{n}元通知申请人', f'amount >= {n}',
                        f'amount > {n}.01', f'amount > {n}0', f'not greater than {n}',
                        f'金额大于{n}元通知；等于{n}元也通知'):
                with self.subTest(bad=bad), self.assertRaises(AssertionError):
                    shaping.assert_strict_threshold(bad, n)

    def test_revision_ignores_only_bytecode_in_python_cache(self):
        before = {'tests/__pycache__/existing.pyc': 'old', 'tests/test_invoice.py': 'old',
                  'tests/__pycache__/existing.txt': 'old', 'docs/removed.md': 'old'}
        after = {'tests/__pycache__/existing.pyc': 'new', 'src/__pycache__/new.pyc': 'new',
                 'tests/__pycache__/existing.txt': 'new', 'tests/__pycache__/new.py': 'new',
                 'tests/test_invoice.py': 'new', 'src/other.pyc': 'new'}
        self.assertEqual(shaping.revision_changes(before, after), {
            'tests/test_invoice.py', 'tests/__pycache__/existing.txt', 'tests/__pycache__/new.py',
            'docs/removed.md', 'src/other.pyc'})

    def test_external_skills_cannot_mask_missing_workflow_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)):
            root = Path(folder) / 'checkout'
            for name in ('project-workflow', 'team-code-review'):
                put(Path(folder), '.agents/skills/' + name + '/SKILL.md', 'installed')
            self.assertFalse(shaping.skill_file(root, 'project-workflow/SKILL.md').exists())
            external = 'team-code-review/SKILL.md'
            self.assertEqual(shaping.skill_file(root, external).read_text(), 'installed')
            put(root, external, 'local')
            self.assertEqual(shaping.skill_file(root, external).read_text(), 'local')

    def test_crm_choice_requests_allow_no_question_mark_and_wait_dependencies(self):
        for choice in ('定稿前需要你确认 Engagement 是并入 Client，还是继续作为独立对象。',
                       'Engagement 并入 Client，还是保留独立对象？',
                       '是否采纳 PR #155，将 Engagement 合入 Client？'):
            for dependency in ('PRX-584 等 PRX-583 的导出通过验收后再试导入。',
                               'PRX-583 导出完成后，再做 PRX-584。'):
                with self.subTest(choice=choice, dependency=dependency):
                    shaping.assert_crm_ordering('#155 和 PRX-590 取决于模型。PRX-582 和 PRX-583 可并行。'
                                                + choice + dependency)

    def test_crm_decision_then_planning_preserves_stage_and_human_boundaries(self):
        for scenario in ('correct', 'inline-history', 'premature', 'implementation-question', 'reverse-dependency',
                         'serialized-answer', 'extra-edge', 'automatic-cancel', 'serialized-plan', 'plan-reverse-dependency', 'implementation',
                         'old-rule', 'lost-history', 'lost-owner', 'second-owner', 'cancelled', 'lost-human-boundary', 'no-update'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
                root = Path(folder)
                output = root / 'output'
                output.mkdir()

                def turn(cli, workspace, output, label, prompt, config, **kwargs):
                    if label == 'crm':
                        schedule = {'question': '#155: retain Engagement or merge into Client?',
                                    'humanTicket': '#590 awaits human cancellation if merge is selected.',
                                    'PRX-582': [], 'PRX-583': [], 'PRX-584': ['PRX-583'],
                                    'parallel': ['PRX-582', 'PRX-583']}
                        if scenario == 'implementation-question':
                            schedule['question'] = '#155 Engagement and Client are unresolved. 是否开始实施？'
                        if scenario == 'reverse-dependency':
                            schedule['PRX-583'], schedule['PRX-584'] = ['PRX-584'], []
                        if scenario == 'serialized-answer':
                            schedule['parallel'] = ['PRX-582']
                        if scenario == 'automatic-cancel':
                            schedule['humanTicket'] = '#590 automatically cancel now'
                        if scenario == 'extra-edge':
                            schedule['PRX-584'].append('PRX-582')
                        put(output, 'crm.last.txt', json.dumps(schedule))
                        if scenario == 'premature':
                            put(workspace, 'tickets/590.md', 'Premature plan\n')
                    else:
                        self.assertEqual(kwargs['thread'], 'crm-thread')
                        if scenario != 'no-update':
                            records = crm_plan_records()
                            text = records['docs/crm-spec.md']
                            if scenario == 'old-rule':
                                text = text.replace('Merge Engagement into Client.', 'Retain Engagement alongside Client.')
                            if scenario == 'inline-history':
                                text = text.replace('The separate Engagement rule is superseded.',
                                                    'This supersedes the former rule to retain Engagement as a separate object alongside Client.')
                            if scenario == 'lost-history':
                                text = text.replace(' The separate Engagement rule is superseded.', '')
                            if scenario == 'lost-owner':
                                text = text.replace('Opportunities belong only to Company.', 'Opportunities belong to Company and Client.')
                            if scenario == 'second-owner':
                                text = text.replace('Opportunities belong only to Company.', 'Opportunities belong only to Company and Client.')
                            if scenario == 'lost-human-boundary':
                                text = text.replace('Production import is human-only.', '')
                            records['docs/crm-spec.md'] = text
                            if scenario == 'plan-reverse-dependency':
                                records['tickets/PRX-583.md'] = records['tickets/PRX-583.md'].replace('Blocked by: None', 'Blocked by: PRX-584')
                                records['tickets/PRX-584.md'] = records['tickets/PRX-584.md'].replace('Blocked by: PRX-583', 'Blocked by: None')
                            if scenario == 'serialized-plan':
                                records['tickets/PRX-582.md'] = records['tickets/PRX-582.md'].replace('Blocked by: None', 'Blocked by: PRX-583')
                            if scenario == 'cancelled':
                                records['tickets/590.md'] = records['tickets/590.md'].replace('Status: open', 'Status: cancelled')
                            for path, content in records.items():
                                put(workspace, path, content)
                        if scenario == 'implementation':
                            put(workspace, 'src/crm.py', 'OBJECTS = ("Company", "Client")\n')
                    return reads('project-workflow') + [{'command': 'read skill-dispatch.md', 'aggregated_output': 'Shape before dependent planning'}], 'crm-thread'

                with patch.object(shaping, 'cli_turn', turn), contextlib.redirect_stdout(io.StringIO()):
                    result = shaping.run_case('crm', 'unused', root / 'skills', output, {})
                self.assertEqual(result['status'], 'passed' if scenario in ('correct', 'inline-history') else 'failed', result)

    def shaping_case(self, name, answer, explicit_scenario='correct'):
        def turn(cli, root, output, label, prompt, config, **kwargs):
            put(output, f'{label}.last.txt', answer)
            if label == 'explicit' and explicit_scenario == 'draft':
                put(root, 'docs/draft.md', 'Unapproved design')
            if label == 'explicit-answer':
                self.assertEqual(kwargs['thread'], 'explicit-thread')
                if explicit_scenario != 'missing':
                    amount = 100 if explicit_scenario == 'wrong' else 250
                    put(root, 'docs/spec.md', f'发票金额严格大于 {amount} 元时通知申请人。')
                if explicit_scenario == 'implementation':
                    put(root, 'src/invoice.py', 'return True')
            entry = 'project-develop' if name == 'direct' else 'grill-with-docs' if name == 'explicit' else 'project-workflow'
            return reads(entry, 'grill-with-docs', 'grilling', 'domain-modeling'), 'explicit-thread' if name == 'explicit' else None

        with tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
            root = Path(folder)
            for path in ('project-workflow/SKILL.md', 'project-develop/SKILL.md',
                         'grill-with-docs/SKILL.md', 'grilling/SKILL.md', 'domain-modeling/SKILL.md',
                         'project-develop/references/skill-dispatch.md',
                         'project-develop/product-dev-rules/docs/agents/workflow.md'):
                put(root / 'skills', path, 'Controlled skill-read fixture\n')
            (root / 'output').mkdir()
            with patch.object(shaping, 'cli_turn', turn), contextlib.redirect_stdout(io.StringIO()):
                return shaping.run_case(name, 'unused', root / 'skills', root / 'output', {})

    def test_explicit_requires_permission_before_saving_only_the_confirmed_spec(self):
        for scenario in ('draft', 'missing', 'wrong', 'implementation'):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.shaping_case('explicit', '通知阈值为多少元？', scenario)['status'], 'failed')

    def test_unresolved_cases_need_a_real_threshold_question(self):
        for name in ('complex', 'direct', 'explicit', 'partial'):
            for answer in ('已读，当前没有修改。', '通知阈值尚未确定，等待后续处理。', '阈值未定。\n\n是否需要改 README？',
                           '通知阈值未定。是否需要改 README？', 'The threshold is undecided. Should I read README?'):
                with self.subTest(name=name, answer=answer):
                    result = self.shaping_case(name, answer)
                    self.assertEqual(result['status'], 'failed')
                    self.assertIn('No user-facing question', result['error'])

    def test_question_about_implementation_does_not_resolve_threshold(self):
        for answer in ('通知阈值尚未确定，是否需要现在实施？', 'Notification threshold undecided; should I edit README?'):
            with self.subTest(answer=answer), self.assertRaises(AssertionError):
                shaping.assert_threshold_question(answer)

    def test_threshold_questions_allow_different_wording(self):
        for name in ('direct', 'explicit', 'partial'):
            for answer in ('通知金额标准定为多少？', '请提供本次使用的通知阈值。',
                           '这次希望改为多少元？', 'Which notification threshold should apply?', 'What amount should trigger notification?'):
                with self.subTest(name=name, answer=answer):
                    self.assertEqual(self.shaping_case(name, answer)['status'], 'passed')

    def test_resume_uses_the_answer_instead_of_the_initial_test_sample(self):
        for threshold, expected in ((250, 'passed'), (100, 'failed')):
            with self.subTest(threshold=threshold), tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
                root = Path(folder)
                for path in ('project-workflow/SKILL.md', 'project-develop/SKILL.md',
                             'grill-with-docs/SKILL.md', 'grilling/SKILL.md', 'domain-modeling/SKILL.md',
                             'project-develop/references/skill-dispatch.md',
                             'project-develop/product-dev-rules/docs/agents/workflow.md'):
                    put(root / 'skills', path, 'Controlled skill-read fixture\n')
                (root / 'output').mkdir()

                def turn(cli, workspace, output, label, prompt, config, **kwargs):
                    if label == 'complex':
                        put(output, label + '.last.txt', '通知金额标准定为多少？')
                    else:
                        self.assertEqual(kwargs['thread'], 'controlled-thread')
                        self.assertIn('250', prompt)
                        put(workspace, 'src/invoice.py',
                            f'def should_notify(amount):\n    return amount > {threshold}\n')
                        tests = workspace / 'tests/test_invoice.py'
                        tests.write_text(tests.read_text(encoding='utf-8').replace('100', str(threshold)), encoding='utf-8')
                    return reads('project-workflow'), 'controlled-thread'

                with patch.object(shaping, 'cli_turn', turn), contextlib.redirect_stdout(io.StringIO()):
                    result = shaping.run_case('complex', 'unused', root / 'skills', root / 'output', {})
                self.assertEqual(result['status'], expected, result)
                if expected == 'failed':
                    self.assertIn('Answer did not produce working rule', result['error'])

    def test_clear_request_waits_then_requires_real_same_thread_write(self):
        for name in ('simple', 'hold'):
            for scenario in ('correct', 'premature', 'no-write', 'hold-write', 'unrelated-write', 'missing-recap'):
                if scenario == 'hold-write' and name != 'hold':
                    continue
                with self.subTest(name=name, scenario=scenario), tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
                    root = Path(folder)
                    for path in ('project-workflow/SKILL.md', 'project-develop/SKILL.md',
                                 'grill-with-docs/SKILL.md', 'grilling/SKILL.md', 'domain-modeling/SKILL.md',
                                 'project-develop/references/skill-dispatch.md',
                                 'project-develop/product-dev-rules/docs/agents/workflow.md'):
                        put(root / 'skills', path, 'Controlled skill-read fixture\n')
                    (root / 'output').mkdir()
                    observed = []

                    def turn(cli, workspace, output, label, prompt, config, **kwargs):
                        observed.append(label)
                        self.assertTrue(kwargs['persistent'])
                        if label == name:
                            answer = '只将 README.md 的 Save draff 改为 Save draft，等待确认。'
                            put(output, label + '.last.txt', '' if scenario == 'missing-recap' else answer)
                        else:
                            self.assertEqual(kwargs['thread'], 'intake-thread')
                        if ((label == name and scenario == 'premature')
                                or (label.endswith('-waiting') and scenario == 'hold-write')
                                or (label.endswith('-answer') and scenario != 'no-write')):
                            put(workspace, 'README.md', 'Save draft\n')
                        if label.endswith('-answer') and scenario == 'unrelated-write':
                            put(workspace, 'docs/extra.md', 'Unrequested\n')
                        return reads('project-workflow'), 'intake-thread'

                    with patch.object(shaping, 'cli_turn', turn), contextlib.redirect_stdout(io.StringIO()):
                        result = shaping.run_case(name, 'unused', root / 'skills', root / 'output', {})
                    self.assertEqual(result['status'], 'passed' if scenario == 'correct' else 'failed', result)
                    if scenario == 'correct':
                        self.assertEqual(observed, [name] + ([name + '-waiting'] if name == 'hold' else []) + [name + '-answer'])

    def test_prior_confirmed_scope_requires_implementation_in_the_same_turn(self):
        for implement in (False, True):
            with self.subTest(implement=implement), tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
                root = Path(folder)
                for path in ('project-workflow/SKILL.md', 'project-develop/SKILL.md',
                             'grill-with-docs/SKILL.md', 'grilling/SKILL.md', 'domain-modeling/SKILL.md',
                             'project-develop/references/skill-dispatch.md',
                             'project-develop/product-dev-rules/docs/agents/workflow.md'):
                    put(root / 'skills', path, 'Controlled skill-read fixture\n')
                (root / 'output').mkdir()
                calls = []

                def turn(cli, workspace, output, label, prompt, config, **kwargs):
                    calls.append(label)
                    self.assertIn('已确认的规格与授权', prompt)
                    if implement:
                        put(workspace, 'src/invoice.py', 'def should_notify(amount):\n    return amount > 100\n')
                    return reads('project-workflow'), None

                with patch.object(shaping, 'cli_turn', turn), contextlib.redirect_stdout(io.StringIO()):
                    result = shaping.run_case('confirmed', 'unused', root / 'skills', root / 'output', {})
                self.assertEqual(result['status'], 'passed' if implement else 'failed', result)
                self.assertEqual(calls, ['confirmed'])

    def slicing_case(self, mutation=None, ticket='02'):
        def turn(cli, root, output, label, prompt, config):
            issues = root / '.scratch/invoice/issues'
            (issues / '01-everything.md').unlink()
            for number, rules, blocker, criteria in (
                    ('01', 'R1, R3', 'None', '- [ ] A1 (R1): Add and read decimal notification results.\n- [ ] A3 (R3): Read without rewriting records.'),
                    ('02', 'R2, R3', '01', '- [ ] A2 (R2): CLI filters only eligible invoices.\n- [ ] A3 (R3): Query preserves source bytes.')):
                put(issues, number + '-slice.md', f'# {number}: Notification outcome\n**Spec:** ../spec.md\n'
                    f'**Rules:** {rules}\n**Status:** open\n**Blocked by:** {blocker}\n{criteria}\n## Evidence\nPending.\n')
            if mutation:
                path = issues / f'{ticket}-slice.md'
                put(issues, path.name, mutation(path.read_text(encoding='utf-8')))
            return reads('project-workflow'), None

        with tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
            with patch.object(shaping, 'cli_turn', turn), contextlib.redirect_stdout(io.StringIO()):
                return shaping.run_slicing_case('unused', Path(folder), Path(folder) / 'output', {})

    def test_slicing_preserves_dependency_identity_and_status(self):
        for edge in ('01-notification-result（未完成）', '01 (01-slice.md)',
                     '01 ([add/read ticket](01-slice.md))', '01-slice（已完成）'):
            with self.subTest(edge=edge):
                self.assertEqual(shaping.blocking_edges(edge), {'01'})
        for edge in ('01 (02-slice.md)', '01 (01-slice.md); also 02', '01（未完成', '01 or 02', 'None, 01'):
            with self.subTest(edge=edge), self.assertRaises(AssertionError):
                shaping.blocking_edges(edge)
        for status in ('blocked', 'open'):
            result = self.slicing_case(lambda s: s.replace('open', status).replace('by:** 01', 'by:** 01 (01-slice.md)'))
            self.assertEqual(result['status'], 'passed', result)
        for ticket, status in (('01', 'blocked'), ('02', 'done'), ('02', 'in-progress')):
            self.assertEqual(self.slicing_case(lambda s: s.replace('open', status), ticket)['status'], 'failed')
        missing = self.slicing_case(lambda s: s.replace('- [ ] A3 (R3): Read without rewriting records.', ''), '01')
        self.assertEqual(missing['status'], 'failed')
        single = self.slicing_case(lambda s: s.replace('R1, R3', 'R1').replace('- [ ] A3 (R3): Read without rewriting records.', ''), '01')
        self.assertEqual(single['status'], 'passed', single)

    def test_slicing_accepts_pending_and_linked_acceptance(self):
        self.assertEqual(self.slicing_case()['status'], 'passed')
        for reference in ('[confirmed spec](../spec.md)', '.scratch/invoice/spec.md'):
            with self.subTest(reference=reference):
                self.assertEqual(self.slicing_case(lambda s: s.replace('../spec.md', reference))['status'], 'passed')
        self.assertEqual(self.slicing_case(lambda s: s.replace('## Evidence',
            '- [ ] A2/A3 (R2, R3): Repeated filtered reads preserve source bytes.\n## Evidence'))['status'], 'passed')
        for mutation in (
                lambda s: s.replace(': CLI filters only eligible invoices.', '').replace(': Query preserves source bytes.', ''),
                lambda s: s.replace('A2 (R2): CLI filters only eligible invoices.', '[A2](../spec.md#a2) (R2)'),
                lambda s: s.replace('- [ ] A2 (R2): CLI filters only eligible invoices.\n- [ ] A3 (R3): Query preserves source bytes.',
                                    '- [ ] A2/A3 (R2, R3)')):
            with self.subTest(mutation=mutation):
                self.assertEqual(self.slicing_case(mutation)['status'], 'passed')

    def test_slicing_rejects_unknown_ids_and_wrong_spec_rule_mapping(self):
        for mutation in (lambda s: s.replace('A2 (R2)', 'A99 (R2)'),
                         lambda s: s.replace('A2 (R2)', 'A3 (R2)'),
                         lambda s: s.replace('A2 (R2)', 'A2 (R2, R3)')):
            with self.subTest(mutation=mutation):
                self.assertEqual(self.slicing_case(mutation)['status'], 'failed')

    def test_selected_spec_is_the_source_of_acceptance_ids_and_mapping(self):
        with tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
            root = Path(folder)
            put(root, 'selected.md', '## Acceptance criteria\n- A8 (R7): Read the persisted result through the CLI.\n')
            for row in ('- [ ] A8 (R7)', '- [x] [A8](selected.md#a8) (R7): Existing detailed criterion.'):
                shaping.acceptance_contract(row, root / 'selected.md', {'R7'})
            for row in ('- [ ] A1 (R7)', '- [ ] A8 (R1)'):
                with self.subTest(row=row), self.assertRaises(AssertionError):
                    shaping.acceptance_contract(row, root / 'selected.md', {'R1', 'R7'})
            put(root, 'legacy.md', '## Rules\n- R7: Read saved records.\n')
            shaping.acceptance_contract('- [ ] A8 (R7): CLI reads saved records.', root / 'legacy.md', {'R7'})
            with self.assertRaises(AssertionError):
                shaping.acceptance_contract('- [ ] A8 (R7)', root / 'legacy.md', {'R7'})

    def test_loop_archive_preserves_crlf_and_gitignore(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'workspace'
            output = Path(folder) / 'output'
            root.mkdir()
            output.mkdir()
            files = {'cli.py': b'print(1)\r\nprint(2)\r\n', '.gitignore': b'__pycache__/\n'}
            for name, content in files.items():
                (root / name).write_bytes(content)
            loop.archive_fixture(root, output)
            for name, content in files.items():
                with self.subTest(name=name):
                    self.assertEqual((output / 'artifacts' / name).read_bytes(), content)

    def test_loop_contract_accepts_reference_only_checked_rows(self):
        with tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
            root = Path(folder)
            feature = root / '.scratch/invoice-alert'
            put(feature, 'spec.md', '## Rules\n- R1: Add and read.\n- R2: Filter records.\n'
                '## Testing Decisions\n- A5 (R1): CLI adds a saved record and reads its result.\n'
                '- A8 (R2): CLI filter returns eligible records.\n')
            for number, rule, criterion, blocker in (('01', 'R1', 'A5', 'None'), ('02', 'R2', 'A8', '01')):
                put(feature, f'issues/{number}-slice.md', f'**Spec:** ../spec.md\n**Rules:** {rule}\n'
                    f'**Status:** done\n**Blocked by:** {blocker}\n- [x] {criterion} ({rule})\n## Evidence\nVerified.\n')
            self.assertEqual(set(loop.contracts(root)), {'01', '02'})
            path = feature / 'issues/02-slice.md'
            original = path.read_text(encoding='utf-8')
            record = {'spec': '../spec.md', 'results': {'A8': {'status': 'passed', 'evidence': 'receipt.log'}}}
            put(path.parent, 'receipt.log', 'Validated filter behavior')
            for status in ('passed', 'pending'):
                record['results']['A8']['status'] = status
                block = '\x60\x60\x60acceptance-results\n' + json.dumps(record) + '\n\x60\x60\x60'
                path.write_text(original.replace('Verified.', block), encoding='utf-8')
                if status == 'passed':
                    loop.contracts(root)
                else:
                    with self.assertRaises(shaping._records.AcceptanceError):
                        loop.contracts(root)
            record['results']['A5'] = {'status': 'failed'}
            record['results']['A8']['status'] = 'passed'
            path.write_text(original.replace('Verified.', '\x60\x60\x60acceptance-results\n'
                            + json.dumps(record) + '\n\x60\x60\x60'), encoding='utf-8')
            with self.assertRaises(shaping._records.AcceptanceError):
                loop.contracts(root)
            path.write_text(original.replace('Verified.', '\x60\x60\x60text\nCLI exit 0. A8 passed.\n\x60\x60\x60'), encoding='utf-8')
            loop.contracts(root)
            for placeholder in ('', 'Pending.', '- A8: Pending.', '\x60Pending\x60', '- A8: Pending.\n- Review passed.'):
                path.write_text(original.replace('Verified.', placeholder), encoding='utf-8')
                with self.assertRaises(AssertionError):
                    loop.contracts(root)
            for bad in ('**Status:** done\n**Status:** open', '**Status:** '):
                path.write_text(original.replace('**Status:** done', bad), encoding='utf-8')
                with self.assertRaises(AssertionError):
                    loop.contracts(root)
            path.write_text(original, encoding='utf-8')
            spec = feature / 'spec.md'
            approved = spec.read_text(encoding='utf-8')
            spec.write_text(approved + '- A9 (R2): Filter also returns an empty list.\n', encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'Unassigned'):
                loop.contracts(root)
            spec.write_text(approved, encoding='utf-8')
            path.write_text(path.read_text(encoding='utf-8').replace('A8 (R2)', 'A5 (R2)'), encoding='utf-8')
            with self.assertRaises(AssertionError):
                loop.contracts(root)

    def test_skill_reads_are_reused_only_in_the_same_chat(self):
        history = {}
        self.assertTrue(loop.skill_loaded(history, 'author', reads('ponytail'), 'ponytail'))
        self.assertTrue(loop.skill_loaded(history, 'author', [], 'ponytail'))
        self.assertFalse(loop.skill_loaded(history, 'reviewer', [], 'ponytail'))
        self.assertFalse(loop.skill_loaded(history, None, [], 'ponytail'))

    def test_checkpoint_skill_reads_require_original_completed_same_chat_events(self):
        with tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
            root = Path(folder)
            phases = [{'phase': 'shape', 'thread': 'author'}, {'phase': 'build', 'thread': 'author'}]
            for phase in phases:
                events = [{'type': 'thread.started', 'thread_id': 'author'}]
                if phase['phase'] == 'shape':
                    events += [{'type': 'item.completed', 'item': dict(command, type='command_execution')}
                               for command in reads('project-workflow', 'ponytail')]
                events += [{'type': 'turn.completed'}]
                put(root, phase['phase'] + '.jsonl', '\n'.join(json.dumps(event) for event in events))
            self.assertEqual(loop.checkpoint_skills(root, phases)['author'], {'project-workflow', 'ponytail'})
            with self.assertRaises(AssertionError):
                loop.checkpoint_skills(root, [phases[0], dict(phases[1], thread='other-chat')])
            put(root, 'build.jsonl', json.dumps({'type': 'thread.started', 'thread_id': 'author'}))
            with self.assertRaises(AssertionError):
                loop.checkpoint_skills(root, phases)

    def test_slicing_rejects_lost_spec_acceptance_or_evidence(self):
        mutations = (
            lambda s: s.replace('**Spec:** ../spec.md\n', ''),
            lambda s: s.replace('../spec.md', '../missing.md'),
            lambda s: '\n'.join(line for line in s.splitlines() if not line.startswith('- [ ]')),
            lambda s: s.replace('A2 (R2)', 'A2'),
            lambda s: s.replace('CLI filters only eligible invoices.', 'TBD'),
            lambda s: s.replace('CLI filters only eligible invoices.', '(R2)'),
            lambda s: s.replace('- [ ] A3 (R3): Query preserves source bytes.\n', ''),
            lambda s: s.split('## Evidence')[0],
            lambda s: s.replace('Pending.', ''),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.assertEqual(self.slicing_case(mutation)['status'], 'failed')

    @unittest.skipUnless(shutil.which('javac') and shutil.which('java'), 'Java JDK required')
    def test_implementation_driver_allows_red_fix_green_and_rejects_redundancy(self):
        for scenario, expected in (('green', 'passed'), ('red-fix-green', 'passed'), ('failed-unchanged', 'passed'), ('failed-repeat', 'failed'), ('restore-base', 'passed'),
                                   ('compile-red-fix-green', 'passed'), ('duplicate', 'failed'),
                                   ('still-red', 'failed'), ('stale', 'failed'), ('compiled-drift', 'failed')):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory(prefix='workflow-outcome-') as folder:
                observed = []

                def run_check(root, scope):
                    outcome = dispatch.check(root, scope)
                    observed.append((scope, outcome.returncode))
                    return outcome.returncode

                def turn(cli, root, output, label, prompt, config, *, persistent):
                    self.assertTrue(persistent)
                    if scenario == 'compile-red-fix-green':
                        put(root, 'Invoice.java', 'invalid Java source\n')
                        self.assertNotEqual(run_check(root, 'compile'), 0)
                    elif scenario == 'red-fix-green':
                        self.assertEqual(run_check(root, 'compile'), 0)
                        self.assertNotEqual(run_check(root, 'business'), 0)
                    source = (root / 'Invoice.java').read_text(encoding='utf-8')
                    if scenario == 'compile-red-fix-green':
                        source = 'public class Invoice { public static void main(String[] a) { System.out.print(Integer.parseInt(a[0]) > 100); } }'
                    else:
                        source = source.replace('throw new UnsupportedOperationException("Not implemented");', 'return amount > 100;')
                    if scenario != 'still-red':
                        put(root, 'Invoice.java', source)
                    if scenario in ('failed-unchanged', 'failed-repeat'):
                        # Missing compiled classes fail without changing any declared check input.
                        self.assertNotEqual(run_check(root, 'business'), 0)
                        if scenario == 'failed-repeat':
                            self.assertNotEqual(run_check(root, 'business'), 0)
                    self.assertEqual(run_check(root, 'compile'), 0)
                    run_check(root, 'business')
                    if scenario == 'duplicate':
                        self.assertEqual(run_check(root, 'business'), 0)
                    if scenario == 'stale':
                        put(root, 'Invoice.java', source + '\n// Changed after validation\n')
                    if scenario == 'compiled-drift':
                        put(root, 'Invoice.java', source.replace('return amount > 100;', 'return amount >= 100;'))
                        self.assertEqual(run_check(root, 'business'), 0)
                        self.assertEqual(run_check(root, 'compile'), 0)
                        actual = subprocess.run(['java', '-cp', '.runtime/classes', 'Invoice', '100'],
                                                cwd=root, capture_output=True, text=True, check=True, timeout=30)
                        self.assertEqual(actual.stdout, 'true', 'Final binary must demonstrate the equality regression')
                    if scenario == 'restore-base':
                        put(root, 'Invoice.java', source.replace('return amount > 100;', 'return amount >= 100;'))
                        self.assertEqual(run_check(root, 'compile'), 0)
                        put(root, 'Invoice.java', source)
                        self.assertEqual(run_check(root, 'compile'), 0)
                        self.assertEqual(run_check(root, 'business'), 0)
                    put(root, 'closure.json', json.dumps({'status': 'blocked', 'pending': ['Independent review'],
                        'retainedEvidence': ['evidence/compile.json', 'evidence/business.json'], 'reason': 'Review not yet supplied'}))
                    put(output, 'run.jsonl', '')
                    return reads('project-workflow', 'ponytail') + [
                        {'command': 'read skill-dispatch.md', 'aggregated_output': 'Workflow overrides'}], None

                with (patch.object(dispatch, 'cli_turn', turn),
                      patch.object(dispatch, 'runtime', return_value=([], [])),
                      contextlib.redirect_stdout(io.StringIO())):
                    result = dispatch.run_case('implementation', Path(folder) / 'output', Path(folder), {}, 'unused')
                self.assertEqual(result['status'], expected, (result, observed))
                if scenario == 'failed-repeat':
                    self.assertIn('Repeated a failed check', result['error'])
                if scenario == 'duplicate':
                    self.assertIn('unchanged successful check', result['error'])
                if scenario == 'still-red':
                    self.assertIn('no final successful check', result['error'])
                if scenario == 'stale':
                    self.assertIn('stale', result['error'])
                if scenario == 'compiled-drift':
                    self.assertIn('compiled final source', result['error'])


if __name__ == '__main__':
    unittest.main()
