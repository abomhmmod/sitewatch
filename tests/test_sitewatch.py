# -*- coding: utf-8 -*-
"""Offline tests of SiteWatch (مراقب المواقع): a fake Telegram records what would be sent, and the network is closed.
No site is read, nothing is sent, state.json is not touched.   Run:  py -3 tests\\test_sitewatch.py"""
import argparse
import copy
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
GROUP_ID = '-1009999999999'
os.environ.update(TELEGRAM_TOKEN='TEST-TOKEN', TELEGRAM_CHAT_ID='4242', TELEGRAM_GROUP_ID=GROUP_ID)

import sitewatch as sw      # noqa: E402

CFG = json.loads((ROOT / 'config.public.json').read_text(encoding='utf-8'))
FOREIGN = {1, 11, 1614, 1631, 1709}     # «عامّ» + topics written by UpdateWatch, MailWatch (two) and WorksWatch
# The source ids are the keys of state.json (seen, groups, topics): they must never change without a migration.
IDS = ['youtube', 'anikoto', 'wco', 'anime4up', 'carateen', 'stardima', 'topcinema', 'impractical-jokers',
       'mycima-series', 'mycima-movies', 'laroza-series', 'laroza-movies', 'fitgirl', 'witanime', 'egydead', 'telepisodes']
# The hub group's topics as sitewatch's state held them on 2026-12-10, before the GitHub source left.
TOPICS_2026_12_10 = {'youtube': 3, 'anikoto': 4, 'wco': 5, 'anime4up': 6, 'carateen': 7, 'topcinema': 9,
                     'impractical-jokers': 10, 'filecr-mine': 11, 'fitgirl': 14, 'github-stars': 15, 'laroza-series': 986}
NAMES_2026_12_10 = {'youtube': '📺 يوتيوب', 'anikoto': '🍥 أنيكوتو', 'wco': '🧸 كرتون WCO', 'anime4up': '🌸 أنمي فور أب',
                    'carateen': '🎨 كارتين وستارديما', 'topcinema': '🍿 توب سينما',
                    'impractical-jokers': '😂 Impractical Jokers', 'filecr-mine': '💿 My Programs',
                    'fitgirl': '🎮 ألعاب FitGirl', 'github-stars': '🐙 إصدارات GitHub',
                    'laroza-series': '📡 مسلسلات وأفلام عربيّة'}
ARABIC = re.compile('[\u0600-\u06ff]')


class FakeTelegram:
    """Stands in for sitewatch.tg: remembers every call and answers like Telegram would."""

    def __init__(self):
        self.calls, self.n, self.fail = [], 100, {}

    def __call__(self, method, files=None, **data):
        self.calls.append((method, data))
        if method in self.fail:
            return dict(self.fail[method])
        self.n += 1
        if method == 'createForumTopic':
            return {'ok': True, 'result': {'message_thread_id': 9000 + self.n}}
        if method == 'sendMediaGroup':
            return {'ok': True, 'result': [{'message_id': self.n}]}
        return {'ok': True, 'result': {'message_id': self.n}}

    def of(self, method):
        return [d for m, d in self.calls if m == method]


def closed(*a, **k):
    raise AssertionError('the tests must not touch the network')


class Base(unittest.TestCase):
    def setUp(self):
        self.tg = FakeTelegram()
        self._saved = {k: getattr(sw, k) for k in ('tg', 'READERS', 'CFG_PATH', 'STATE_PATH', 'entry_photo')}
        self._net = {k: getattr(sw.requests, k) for k in ('get', 'post', 'head', 'request')}
        self._sleep = sw.time.sleep
        sw.tg = self.tg
        sw.time.sleep = lambda s: None
        sw.entry_photo = lambda src, it: None
        for k in self._net:
            setattr(sw.requests, k, closed)

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(sw, k, v)
        for k, v in self._net.items():
            setattr(sw.requests, k, v)
        sw.time.sleep = self._sleep

    def state(self, topics=None, names=None):
        return {'group': {'id': GROUP_ID, 'topics': dict(TOPICS_2026_12_10 if topics is None else topics),
                          'names': dict(NAMES_2026_12_10 if names is None else names), 'unpin': ['impractical-jokers']}}


class Config(unittest.TestCase):
    def test_ids_are_the_state_keys_and_did_not_change(self):
        self.assertEqual([s['id'] for s in CFG['sources']], IDS)

    def test_every_source_has_a_reader(self):
        for s in CFG['sources']:
            self.assertIn(s['type'], sw.READERS, s['id'])

    def test_github_releases_left_for_updatewatch(self):
        self.assertFalse(any('github' in json.dumps(s).lower() for s in CFG['sources']))
        self.assertNotIn('github_releases', sw.READERS)
        for gone in ('read_github_releases', 'gh_get', 'beta', 'BETA'):
            self.assertFalse(hasattr(sw, gone), gone)
        for wf in (ROOT / '.github' / 'workflows').glob('*.yml'):
            self.assertNotIn('GITHUB_TOKEN', wf.read_text(encoding='utf-8'), wf.name)

    def test_names_shown_to_the_owner_are_arabic(self):
        latin_ok = {'Impractical Jokers', 'Telepisodes'}      # no common Arabic spelling: the rule keeps them
        for s in CFG['sources']:
            self.assertTrue(ARABIC.search(s['name']) or s['name'] in latin_ok, s['name'])
            title = sw.topic_title(s)
            self.assertTrue(ARABIC.search(title) or s['name'] in latin_ok, title)

    def test_foreign_topics_are_declared_by_number(self):
        self.assertEqual(CFG['keep_topics'], [11, 1614, 1631, 1709])
        self.assertEqual(sw.foreign_topics(CFG), FOREIGN)
        self.assertEqual(sw.foreign_topics(None), {1})


class Topics(Base):
    def test_the_first_scan_deletes_the_github_topic_and_only_it(self):
        st = self.state()
        g = sw.Group(st, cfg=CFG)
        g.ensure_topics(CFG)
        self.assertEqual(self.tg.of('deleteForumTopic'), [{'chat_id': GROUP_ID, 'message_thread_id': 15}])
        self.assertNotIn('github-stars', st['group']['topics'])
        self.assertNotIn('github-stars', st['group']['names'])
        self.assertEqual(self.tg.of('createForumTopic'), [])          # every enabled source already has its topic
        # the only rename is the spelling of Carateen's topic (كارتين → كراتين)
        self.assertEqual(self.tg.of('editForumTopic'),
                         [{'chat_id': GROUP_ID, 'message_thread_id': 7, 'name': '🎨 كراتين وستارديما'}])

    def test_the_old_programs_key_is_forgotten_not_deleted(self):
        st = self.state()
        sw.Group(st, cfg=CFG).ensure_topics(CFG)
        self.assertNotIn('filecr-mine', st['group']['topics'])
        self.assertNotIn('filecr-mine', st['group']['names'])       # «My Programs» is gone with it
        touched = {d.get('message_thread_id') for m, d in self.tg.calls}
        self.assertFalse(touched & FOREIGN, touched)

    def test_a_second_scan_changes_nothing(self):
        st = self.state()
        sw.Group(st, cfg=CFG).ensure_topics(CFG)
        before, self.tg.calls = copy.deepcopy(st), []
        sw.Group(st, cfg=CFG).ensure_topics(CFG)
        self.assertEqual(self.tg.calls, [])
        self.assertEqual(st, before)

    def test_foreign_topics_are_never_deleted_or_renamed_whatever_the_state_says(self):
        topics = {'old-a': 11, 'old-b': 1614, 'old-c': 1631, 'old-d': 1709, 'old-e': 1, 'youtube': 3}
        st = self.state(topics, {k: 'x' for k in topics})
        g = sw.Group(st, cfg=CFG)
        g.ensure_topics(CFG)
        for m, d in self.tg.calls:
            self.assertNotIn(d.get('message_thread_id'), FOREIGN, (m, d))
        self.assertEqual(self.tg.of('deleteForumTopic'), [])
        self.assertEqual({k for k in st['group']['topics'] if k.startswith('old-')}, set())

    def test_drop_refuses_a_foreign_topic_even_when_called_directly(self):
        for tid in sorted(FOREIGN):
            st = self.state({'x': tid}, {})
            g = sw.Group(st, cfg=CFG)
            g.drop('x')
            self.assertEqual(self.tg.calls, [], tid)
            self.assertNotIn('x', st['group']['topics'])

    def test_a_source_key_pointing_at_a_foreign_topic_is_not_renamed(self):
        st = self.state({'youtube': 1709}, {'youtube': 'wrong'})
        sw.Group(st, cfg=CFG).ensure_topics(CFG)
        self.assertEqual(self.tg.of('editForumTopic'), [])
        self.assertEqual(self.tg.of('deleteForumTopic'), [])

    def test_general_is_written_without_a_thread_and_never_managed(self):
        g = sw.Group(self.state(), cfg=CFG)
        g.general('x')
        g.alert('y')
        for d in self.tg.of('sendMessage'):
            self.assertNotIn('message_thread_id', d)
        self.assertFalse([m for m, _ in self.tg.calls if 'General' in m])     # no editGeneralForumTopic and the like

    def test_a_removed_source_loses_its_topic_and_a_kept_key_does_not(self):
        cfg = copy.deepcopy(CFG)
        cfg['sources'] = [s for s in cfg['sources'] if s['id'] != 'fitgirl']
        st = self.state({'fitgirl': 14, 'youtube': 3}, {'youtube': '📺 يوتيوب'})
        sw.Group(st, cfg=cfg).ensure_topics(cfg)
        self.assertEqual([d['message_thread_id'] for d in self.tg.of('deleteForumTopic')], [14])
        cfg['keep_topics'] = cfg['keep_topics'] + ['fitgirl']
        self.tg.calls = []
        st = self.state({'fitgirl': 14, 'youtube': 3}, {'youtube': '📺 يوتيوب'})
        sw.Group(st, cfg=cfg).ensure_topics(cfg)
        self.assertEqual(self.tg.of('deleteForumTopic'), [])
        self.assertEqual(st['group']['topics']['fitgirl'], 14)

    def test_a_failed_delete_is_tried_again_next_scan(self):
        self.tg.fail['deleteForumTopic'] = {'ok': False, 'error_code': 400, 'description': 'Bad Request: something else'}
        st = self.state()
        sw.Group(st, cfg=CFG).ensure_topics(CFG)
        self.assertEqual(st['group']['topics'].get('github-stars'), 15)

    def test_the_live_state_loses_nothing_it_should_keep(self):
        live = json.loads((ROOT / 'state.json').read_text(encoding='utf-8'))
        st = {'group': dict(live.get('group') or {}, id=GROUP_ID)}
        st['group'] = copy.deepcopy(st['group'])
        mine = {sw.topic_key(s) for s in CFG['sources']}
        sw.Group(st, cfg=CFG).ensure_topics(CFG)
        for m, d in self.tg.calls:
            self.assertNotIn(d.get('message_thread_id'), FOREIGN, (m, d))
        gone = {k for k in (live.get('group') or {}).get('topics', {}) if k not in st['group']['topics']}
        self.assertFalse(gone & mine, gone)


class State(unittest.TestCase):
    def test_prune_drops_removed_sources_and_keeps_paused_ones(self):
        st = {'seen': {'youtube': ['a'], 'github-stars': ['o/r#1'], 'witanime': ['w']},
              'groups': {'youtube': ['UC1'], 'github-stars': ['o/r']},
              'last_new': {'github-stars': 't', 'anikoto': 't'}, 'checked': {'github-stars': 't', 'wco': 't'},
              'fail': {'github-stars': 2}, 'off': ['witanime', 'egydead', 'telepisodes', 'gone'],
              'group': {'topics': {'youtube': 3}}, 'status_msg': 25}
        self.assertEqual(sw.prune_state(CFG, st), ['github-stars', 'gone'])
        self.assertEqual(st['seen'], {'youtube': ['a'], 'witanime': ['w']})
        self.assertEqual(st['groups'], {'youtube': ['UC1']})
        self.assertEqual(st['last_new'], {'anikoto': 't'})
        self.assertEqual(st['checked'], {'wco': 't'})
        self.assertEqual(st['fail'], {})
        self.assertEqual(st['off'], ['witanime', 'egydead', 'telepisodes'])
        self.assertEqual(st['status_msg'], 25)
        self.assertEqual(sw.prune_state(CFG, st), [])

    def test_item_keys_did_not_change(self):
        self.assertEqual(sw.same('https://topcinemaa.vip/x/?p=1'), '/x/?p=1')
        self.assertEqual(sw.same('yt:video:abc'), 'yt:video:abc')
        self.assertEqual(sw.title_key('مُسَلْسَل  الأخيرة: حلقة ٥ — (HD)'), 't:مسلسل الاخيره حلقه ٥ hd')
        self.assertEqual(sw.title_key('Fîlm_Name!!'), 't:fîlm name')


class Run(Base):
    """A whole scan with fake readers: seeding, sending, the status message, the alerts and the saved state."""

    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.cfg = {'keep_topics': [11, 1614, 1631, 1709], 'sources': [
            {'id': 'anikoto', 'icon': '🍥', 'name': 'أنيكوتو', 'topic_name': '🍥 أنيكوتو', 'type': 'fake'},
            {'id': 'fitgirl', 'icon': '🎮', 'name': 'ألعاب FitGirl', 'topic_name': '🎮 ألعاب FitGirl', 'type': 'fake'}]}
        sw.CFG_PATH, sw.STATE_PATH = d / 'config.json', d / 'state.json'
        sw.CFG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding='utf-8')
        self.items = {'anikoto': [], 'fitgirl': []}
        self.broken = set()

        def reader(src):
            if src['id'] in self.broken:
                raise ValueError('site down')
            return list(self.items[src['id']])
        sw.READERS = {'fake': reader}

    def tearDown(self):
        super().tearDown()
        self.dir.cleanup()

    def scan(self):
        self.tg.calls = []
        sw.run(argparse.Namespace(dry=False, probe=False))
        return json.loads(sw.STATE_PATH.read_text(encoding='utf-8'))

    @staticmethod
    def ep(n):
        return {'key': f'https://site.example/show/ep-{n}', 'title': f'Show — الحلقة {n}', 'url': f'https://site.example/show/ep-{n}'}

    def test_seed_then_send_once_with_arabic_headers(self):
        self.items['anikoto'] = [self.ep(1)]
        self.items['fitgirl'] = [self.ep(7)]
        st = self.scan()
        self.assertEqual(len(self.tg.of('createForumTopic')), 2)
        texts = [d['text'] for d in self.tg.of('sendMessage')]
        self.assertEqual(len(texts), 1)                                # the first scan sends the status message only
        self.assertIn('حال المواقع', texts[0])
        self.assertIn('🍥 أنيكوتو — أوّل فحص', texts[0])
        self.assertEqual(st['seen']['anikoto'], [self.ep(1)['key']])
        thread = st['group']['topics']['anikoto']

        self.items['anikoto'] = [self.ep(2), self.ep(1)]
        st = self.scan()
        sent = self.tg.of('sendMessage')
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['message_thread_id'], thread)
        self.assertTrue(sent[0]['text'].startswith('🍥 <b>أنيكوتو</b> · جديدٌ واحد\n'), sent[0]['text'])
        self.assertIn('ep-2', sent[0]['text'])
        status = self.tg.of('editMessageText')[0]['text']
        self.assertIn('🍥 أنيكوتو — <b>جديدٌ واحد</b>', status)
        self.assertIn('🎮 ألعاب FitGirl — لا جديد', status)
        self.assertEqual(st['seen']['anikoto'][0], self.ep(2)['key'])

        st = self.scan()                                               # nothing new: nothing is sent again
        self.assertEqual(self.tg.of('sendMessage'), [])
        self.assertEqual(self.tg.of('sendPhoto') + self.tg.of('sendMediaGroup'), [])

    def test_one_alert_in_general_after_three_failures_and_one_on_recovery(self):
        self.items['anikoto'] = [self.ep(1)]
        self.scan()
        self.broken = {'anikoto'}
        alerts = []
        for _ in range(4):
            self.scan()
            alerts += [d for d in self.tg.of('sendMessage') if 'لم أستطع فحص' in d['text']]
        self.assertEqual(len(alerts), 1)
        self.assertIn('«أنيكوتو»', alerts[0]['text'])
        self.assertEqual(alerts[0]['chat_id'], GROUP_ID)               # in «عامّ» of the group, not twice
        self.assertNotIn('message_thread_id', alerts[0])
        self.broken = set()
        st = self.scan()
        back = [d for d in self.tg.of('sendMessage') if 'عاد فحص' in d['text']]
        self.assertEqual(len(back), 1)
        self.assertEqual(st['fail'], {})

    def test_a_failed_send_is_not_recorded(self):
        self.items['anikoto'] = [self.ep(1)]
        self.scan()
        self.items['anikoto'] = [self.ep(2), self.ep(1)]
        self.tg.fail['sendMessage'] = {'ok': False, 'error_code': 400, 'description': 'Bad Request: boom'}
        st = self.scan()
        self.assertEqual(st['seen']['anikoto'], [self.ep(1)['key']])
        del self.tg.fail['sendMessage']
        st = self.scan()
        self.assertEqual(st['seen']['anikoto'][0], self.ep(2)['key'])

    def test_a_removed_source_leaves_the_saved_state(self):
        self.items['anikoto'] = [self.ep(1)]
        self.items['fitgirl'] = [self.ep(7)]
        st = self.scan()
        gone = st['group']['topics']['fitgirl']
        self.cfg['sources'] = self.cfg['sources'][:1]
        sw.CFG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding='utf-8')
        st = self.scan()
        self.assertEqual([d['message_thread_id'] for d in self.tg.of('deleteForumTopic')], [gone])
        for part in ('seen', 'checked', 'last_new', 'fail', 'groups'):
            self.assertNotIn('fitgirl', st.get(part, {}), part)
        self.assertNotIn('fitgirl', st['group']['topics'])

    def test_the_test_message_names_the_bot(self):
        argv, sys.argv = sys.argv, ['sitewatch.py', '--test']
        try:
            with self.assertRaises(SystemExit) as e:
                sw.main()
        finally:
            sys.argv = argv
        self.assertEqual(e.exception.code, 0)
        texts = [d['text'] for d in self.tg.of('sendMessage')]
        self.assertEqual(texts, ['✅ مراقب المواقع يعمل.', '✅ مراقب المواقع يعمل في مجموعة «صندوق التنبيهات».'])


class Messages(Base):
    def test_episodes_of_one_series_share_a_line(self):
        src = {'id': 'x', 'icon': '🌸', 'name': 'أنمي فور أب'}
        items = [{'key': str(n), 'title': f'انمي Naruto الحلقة {n} مترجمة', 'url': f'https://a.example/{n}'} for n in (3, 4, 5)]
        text = sw.fmt_site(src, items)[0]
        self.assertTrue(text.startswith('🌸 <b>أنمي فور أب</b> · 3 جديدة\n'))
        self.assertIn('Naruto</a> — الحلقات 3–5', text)

    def test_albums_fall_back_to_a_plain_list_without_photos(self):
        src = {'id': 'x', 'icon': '🎮', 'name': 'ألعاب FitGirl'}
        out = sw.site_albums(src, [{'key': 'a', 'title': 'Game One', 'url': 'https://g.example/1'}])
        self.assertEqual(len(out), 1)
        text, pics, plain = out[0]
        self.assertEqual(pics, [])
        self.assertEqual(text, plain)
        self.assertTrue(text.startswith('🎮 <b>ألعاب FitGirl</b> · جديدٌ واحد\n• '))


class Naming(unittest.TestCase):
    """One naming system: «مراقب المواقع», «تيليغرام», topic «عامّ»; no leftovers of the old names."""
    BAD = ['تيلغرام', 'بوت المواقع', 'My Works', 'My Programs', 'Arabic Series & Movies', 'فاحص التحديثات']

    def files(self):
        for p in ROOT.rglob('*'):
            if p.is_file() and '.git' not in p.parts and p.name != 'state.json' and p.parent.name not in ('__pycache__', 'secrets', 'tests') \
                    and p.suffix in ('.py', '.md', '.json', '.yml', '.gs', '.cmd', '.txt'):
                yield p

    def test_no_old_names_anywhere(self):
        for p in self.files():
            text = p.read_text(encoding='utf-8')
            for bad in self.BAD:
                self.assertNotIn(bad, text, f'{p.name}: {bad}')
            self.assertIsNone(re.search(r'\bGeneral\b', text), f'{p.name}: General')

    def test_no_personal_address_in_a_public_repo(self):
        # the repo is public and its commits use noreply addresses: no account name or e-mail belongs in its files
        mail = re.compile(r'[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com)[A-Za-z0-9-]+\.[A-Za-z]{2,}')
        for p in list(self.files()) + [ROOT / 'tests' / 'test_sitewatch.py']:
            text = p.read_text(encoding='utf-8')
            self.assertIsNone(mail.search(text), f'{p.name} holds an e-mail address')

    def test_the_guide_has_its_title_and_six_chapters_in_order(self):
        guide = (ROOT / 'اقرأني.md').read_text(encoding='utf-8')
        self.assertTrue(guide.startswith('# SiteWatch · مراقب المواقع\n'))
        heads = re.findall(r'^## (.+)$', guide, re.M)
        self.assertEqual(heads[:6], ['ماذا يفعل', 'أين يعمل ومتى', 'كيف أشغّله وأوقفه', 'أين أسراره',
                                     'ماذا أفعل إذا توقّف', 'ما لا يفعله'])
        readme = (ROOT / 'README.md').read_text(encoding='utf-8').strip().splitlines()
        self.assertEqual(readme[0], '# SiteWatch · مراقب المواقع')
        self.assertLessEqual(len([line for line in readme if line.strip()]), 2)

    def test_the_apps_script_only_answers_playlist_buttons(self):
        code = (ROOT / 'apps-script' / 'Code.gs').read_text(encoding='utf-8')
        self.assertIn("/^([pu]):([\\w-]+):([\\w-]{11})$/", code)
        self.assertNotIn('/^m:/', code)                                # MailWatch's old relay is gone from the repo
        self.assertTrue((ROOT / 'apps-script' / 'نشر.md').exists())

    def test_the_wake_chain_is_still_wired(self):
        wf = (ROOT / '.github' / 'workflows' / 'sitewatch.yml').read_text(encoding='utf-8')
        for must in ('name: sitewatch\n', "cron: '23 */3 * * *'", 'workflow_dispatch:', 'name: wake-60', 'needs: run',
                     '/dispatches', 'python sitewatch.py\n'):
            self.assertIn(must, wf, must)


if __name__ == '__main__':
    unittest.main(verbosity=1)
