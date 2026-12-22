"""The repair loop without a model, a build or an emulator: what is sent, what is refused, when it stops and how it continues."""
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from haprepair import layout_repair_loop as loop
from haprepair.layout_consistency import ROLES
from haprepair.portal_local_model import PortalLocalModel
from haprepair.portal_model import ModelAPIError

FILE = 'entry/src/main/ets/pages/Editor.ets'
LABELS = ['粗体', '斜体', '图片']
BAR = '\n'.join(f"""            Button('{label}').height(30)
              .onClick(() => {{ this.act('{label}'); }})""" for label in LABELS)
SOURCE = f"""import router from '@ohos.router';

@Entry
struct Editor {{
  build() {{
    Column() {{
        Scroll() {{
          Row({{ space: 6 }}) {{
{BAR}
          }}
        }}
        .scrollable(ScrollDirection.Horizontal)
        .height(40)
      Text('正文')
        Flex({{ wrap: FlexWrap.Wrap }}) {{
        }}
    }}
  }}
}}
"""
WRAP = [dict(path=FILE, old='        Scroll() {\n          Row({ space: 6 }) {', new='        Flex({ wrap: FlexWrap.Wrap }) {'),
        dict(path=FILE, old='          }\n        }\n        .scrollable(ScrollDirection.Horizontal)\n        .height(40)', new='        }')]
SPACE = [dict(path=FILE, old='Flex({ wrap: FlexWrap.Wrap })', new='Flex({ wrap: FlexWrap.Wrap, space: { main: 6, cross: 6 } })')]


def page(gap=20, hidden=False, keyboard=False, extra=()):
    """Three buttons in a row; with `hidden` the phone shows the last one partly and reports that it must be scrolled."""
    def subject(index, state='visible'):
        box = [10+index*(100+gap), 50, 110+index*(100+gap), 90]
        return dict(label=LABELS[index], type='Button', state=state, hidden_px={'right': 33} if state != 'visible' else {}, findings=[], box=box, laid_out=box)
    subjects = {r: [subject(0), subject(1), subject(2, 'partly-scrolled' if hidden and r == 'phone' else 'visible')] for r in ROLES}
    checks = list(extra)
    if hidden:
        checks.append(dict(kind='layout', classification='needs_scroll_on_some_devices', status='review', label='图片', detail='',
                           actual={r: dict(state=subjects[r][2]['state'], hidden_px=subjects[r][2]['hidden_px']) for r in ROLES}))
    return dict(label='editor', keyboard=dict.fromkeys(ROLES, keyboard), subjects=subjects, checks=checks)


def envelope(edits, reason='stop'):
    return dict(choices=[dict(finish_reason=reason, message=dict(content=json.dumps(dict(rationale='fixture', edits=edits))))])


class LoopTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source, self.folder = self.root/'source', self.root/'run'
        (self.source/FILE).parent.mkdir(parents=True)
        (self.source/FILE).write_bytes(SOURCE.encode())
        self.folder.mkdir()
        self.sent, self.replies, self.walks, self.builds = [], [], [], []
        blocked = patch('socket.socket.connect', side_effect=AssertionError('network used offline'))
        blocked.start()
        self.addCleanup(blocked.stop)

    def build(self, number, source, patch_):
        self.builds.append(number)
        target = self.root/f'build-{number}'
        (target/FILE).parent.mkdir(parents=True)
        text = patch_['files'][0]['content'] if patch_ else (Path(source)/FILE).read_text(encoding='utf-8')
        (target/FILE).write_bytes(text.encode())
        return dict(ok='broken' not in text, source=str(target), log='ERROR: broken' if 'broken' in text else '')

    def walk(self, number):
        self.walks.append(number)
        if number == 0:
            return [page(hidden=True)]
        text = (self.root/f'build-{number}'/FILE).read_text(encoding='utf-8')
        return [page(hidden='Scroll()' in text, gap=20 if 'space:' in text else 0)]

    def tasks(self, number):
        return dict(pages=self.walk(number), failed=[])

    def make(self, requests=3, **other):
        approval = dict(authorized=True, maxRequests=requests, maxOutputTokens=loop.MAX_OUTPUT, endpoint=loop.ENDPOINT, model='DeepSeek-V4.1-Flash')
        self.model = loop.ApprovedModel(self.folder, approval)
        self.model.configure(dict(apiKey='offline-fixture-key'))
        work = dict(build=self.build, walk=self.walk, tasks=self.tasks, log=lambda text: None)
        made = loop.Loop(self.folder, self.source, self.model, **dict(work, **other))
        base = made.detect()
        approval['firstBodySHA256'] = loop.digest(self.model.body(loop.compose(self.source, base['file'], base['ranges'], base['report'])))
        return made

    def send(self, made):
        def answer(model, settings, body, attempt=None):
            self.sent.append(body)
            reply = self.replies[len(self.sent)-1]
            if isinstance(reply, Exception):
                raise reply
            return reply
        with patch.object(PortalLocalModel, '_request', answer):
            return made.run()

    def user(self, index):
        return json.loads(self.sent[index]['messages'][1]['content'])

    def test_second_request_reports_what_the_first_patch_broke(self):
        self.replies = [envelope(WRAP), envelope(SPACE)]
        outcome = self.send(self.make())
        self.assertEqual((outcome['status'], outcome['requests']), ('repaired', 2))
        first, second = self.user(0), self.user(1)
        self.assertEqual(first['layout_report'], [dict(button='图片', phone='cut off by 33px on the right', tablet='fully visible', **{'2in1': 'fully visible'})])
        self.assertNotIn('previous_attempt', first)
        self.assertEqual([r['device'] for r in second['layout_report']], list(ROLES))
        self.assertIn('0px between neighbouring buttons of a row (before the first edit: 20px', second['layout_report'][0]['observed'])
        self.assertEqual(second['previous_attempt']['edits'], WRAP)
        self.assertIn('Flex({ wrap: FlexWrap.Wrap }) {', second['files'][FILE])
        self.assertNotIn("Text('正文')", second['files'][FILE])
        self.assertTrue(all(b['max_tokens'] == 8192 and b['thinking'] == {'type': 'disabled'} for b in self.sent))
        self.assertNotIn(str(self.root), json.dumps(self.sent, ensure_ascii=False))

    def test_first_patch_can_be_enough(self):
        self.replies = [envelope(WRAP[1:] + [dict(WRAP[0], new='        Flex({ wrap: FlexWrap.Wrap, space: { main: 6 } }) {')])]
        self.assertEqual(self.send(self.make())['requests'], 1)

    def test_functional_failure_is_reported_back(self):
        self.replies = [envelope(WRAP[1:] + [dict(WRAP[0], new='        Flex({ wrap: FlexWrap.Wrap, space: { main: 6 } }) {')]), envelope([])]
        outcome = self.send(self.make(tasks=lambda number: dict(pages=self.walk(number), failed=['phone N02-edit-restart'])))
        self.assertEqual(outcome['status'], 'abstained')
        self.assertEqual(self.user(1)['layout_report'], [dict(task='phone N02-edit-restart', observed='passed before your edit, fails after it')])

    def test_never_more_requests_than_approved(self):
        self.replies = [envelope(WRAP)]*5
        made = self.make(requests=1)
        outcome = self.send(made)
        self.assertEqual((outcome['status'], len(self.sent)), ('budget-used', 1))
        (self.folder/'outcome.json').unlink()
        with self.assertRaises(ModelAPIError), patch.object(PortalLocalModel, '_request', side_effect=AssertionError('sent')):
            self.model._request(self.model.public(), self.sent[0])
        self.assertEqual(self.send(self.make(requests=1))['requests'], 1)
        self.assertEqual(len(self.sent), 1)
        with self.assertRaises(ModelAPIError):
            self.model.approval['maxRequests'] = 4
            self.model._request(self.model.public(), self.sent[0])

    def test_other_first_request_is_not_sent(self):
        made = self.make()
        self.model.approval['firstBodySHA256'] = '0'*64
        with self.assertRaisesRegex(ModelAPIError, '超出已批准的范围'):
            self.send(made)
        self.assertEqual((self.sent, self.model.used()), ([], 0))

    def test_cut_off_reply_repeats_the_same_question(self):
        self.replies = [envelope(WRAP, 'length'), envelope(WRAP), envelope(SPACE)]
        outcome = self.send(self.make())
        self.assertEqual((outcome['status'], outcome['requests']), ('repaired', 3))
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertIn('cut off', outcome['rounds'][0]['reason'])

    def test_rejected_reply_is_explained_and_not_built(self):
        removed = [dict(path=FILE, old="            Button('图片').height(30)\n              .onClick(() => { this.act('图片'); })\n", new='')]
        self.replies = [envelope(removed), envelope(WRAP[1:] + [dict(WRAP[0], new='        Flex({ space: 6 }) {')])]
        outcome = self.send(self.make())
        self.assertEqual((outcome['status'], self.builds), ('repaired', [0, 2]))
        self.assertIn('a button, its order', self.user(1)['previous_attempt']['rejected'])
        self.assertIn("Button('图片')", self.user(1)['files'][FILE])
        self.assertIn('were not applied', self.user(1)['goal'])

    def test_build_failure_is_explained_and_source_stays(self):
        self.replies = [envelope([dict(WRAP[0], new='        broken() {\n          Row() {')]), envelope(WRAP), envelope(SPACE)]
        self.assertEqual(self.send(self.make())['status'], 'repaired')
        self.assertEqual(self.user(1)['previous_attempt']['rejected'], 'the build failed: ERROR: broken')
        self.assertIn('Scroll()', self.user(1)['files'][FILE])

    def test_device_failure_continues_without_a_new_request(self):
        self.replies, failures = [envelope(WRAP), envelope(SPACE)], [RuntimeError('emulator')]

        def walk(number):
            if number == 1 and failures:
                raise failures.pop()
            return self.walk(number)
        with self.assertRaisesRegex(RuntimeError, 'emulator'):
            self.send(self.make(walk=walk))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual((self.send(self.make(walk=walk))['status'], len(self.sent)), ('repaired', 2))
        self.assertEqual(self.builds, [0, 1, 2])

    def test_no_answer_stops_and_counts(self):
        self.replies = [ModelAPIError('模型服务请求失败'), envelope(WRAP), envelope(SPACE)]
        with self.assertRaisesRegex(ConnectionError, '没有自动重发'):
            self.send(self.make())
        self.assertEqual(self.model.used(), 1)
        self.assertEqual(self.send(self.make())['requests'], 3)

    def test_interrupted_after_sending_is_not_sent_again(self):
        self.replies = [envelope(WRAP), envelope(SPACE)]
        made = self.make()
        with patch.object(loop, 'check_reply', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.send(made)
        self.assertEqual((self.send(self.make())['requests'], len(self.sent)), (2, 2))

    def test_findings_of_the_unedited_application_are_not_blamed_on_the_edit(self):
        old = dict(kind='label', classification='shared_layout_issue', status='failed', label='×', detail='看不到文字', actual={})
        new = dict(old, label='保存')
        before = loop.baseline([page(hidden=True, extra=[old])], LABELS)
        self.assertEqual(loop.remaining([page(extra=[old])], LABELS, before), [])
        self.assertEqual([r['control'] for r in loop.remaining([page(extra=[old, new])], LABELS, before)], ['保存'])
        self.assertEqual(loop.remaining([page(extra=[new])], LABELS, dict(before, findings=before['findings']+[loop._key(new)])), [])

    def test_new_difference_on_another_page_is_left_to_a_person(self):
        order = dict(kind='order', classification='cross_device_layout_difference', status='failed', label='控件先后顺序', detail='只报告严格颠倒', actual=[dict(first='甲', second='乙')])
        other = dict(label='main', keyboard=dict.fromkeys(ROLES, False), subjects={r: [] for r in ROLES}, checks=[order])
        before = loop.baseline([page(hidden=True)], LABELS)
        rows = loop.remaining([page(), other], LABELS, before)
        self.assertEqual([r['page'] for r in rows], [loop.OTHER_PAGE])
        self.assertIn('甲', rows[0]['observed'])
        self.assertEqual(loop.remaining([page(extra=[order])], LABELS, before)[0]['page'], loop.TARGET_PAGE)
        self.replies = [envelope(WRAP[1:] + [dict(WRAP[0], new='        Flex({ wrap: FlexWrap.Wrap, space: { main: 6 } }) {')])]
        outcome = self.send(self.make(tasks=lambda number: dict(pages=self.walk(number)+[other], failed=[])))
        self.assertEqual((outcome['status'], outcome['requests']), ('needs-person', 1))

    def test_edits_are_matched_in_the_supplied_lines_only(self):
        text, ranges = 'import a\nzz\nFlex {\n  B\n}\nFlex {\n', [[1, 1], [3, 5]]
        self.assertEqual(loop.whole_ranges([dict(path='p', old='Flex {', new='Flex 6 {'), dict(path='p', old='Flex 6 {\n  B', new='Flex 6 {\n  C')], 'p', text, ranges),
                         [dict(path='p', old='Flex {\n  B\n}\n', new='Flex 6 {\n  C\n}\n')])
        for item, reason in ((dict(path='p', old='zz', new='y'), 'edit 1: its old text occurs 0 times'), (dict(path='q', old='B', new='C'), 'must name p'),
                             (dict(path='p', old='a', new='a'), 'occurs 1 times'), (dict(path='p', old='', new='a'), 'occurs 0 times'), (dict(path='p', old='B'), 'must name p')):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, reason):
                loop.whole_ranges([item], 'p', text, ranges)

    def test_long_text_that_scrolls_is_not_chosen(self):
        scrolled = dict(kind='layout', classification='needs_scroll_on_some_devices', status='review', label='很长的说明', detail='', actual={})
        first = page(extra=[scrolled])
        for role in ROLES:
            first['subjects'][role].append(dict(first['subjects'][role][0], label='很长的说明', type='Text'))
        self.assertEqual([c['label'] for c in loop.finding([first, page(hidden=True)])], ['图片'])
        self.assertEqual(loop.finding([first]), [])

    def test_without_a_target_page_nothing_is_decided(self):
        with self.assertRaisesRegex(ValueError, '没有可判断的目标页面'):
            loop.remaining([page(keyboard=True)], LABELS, dict(gaps={}, findings=[]))

    def test_only_the_relay_address_is_resolved(self):
        def names(address):
            return lambda *a: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, 443))]
        for address, allowed in (('104.21.61.126', True), ('198.18.0.189', True), ('192.168.1.5', False), ('127.0.0.1', False)):
            with self.subTest(address=address), patch('socket.getaddrinfo', names(address)), loop.relay_address():
                if allowed:
                    self.assertEqual(socket.getaddrinfo('diandiangpt.top', 443, 0, socket.SOCK_STREAM)[0][4][0], address)
                else:
                    self.assertRaises(OSError, socket.getaddrinfo, 'diandiangpt.top', 443, 0, socket.SOCK_STREAM)
                self.assertRaises(OSError, socket.getaddrinfo, 'example.com', 443, 0, socket.SOCK_STREAM)


if __name__ == '__main__':
    unittest.main()
