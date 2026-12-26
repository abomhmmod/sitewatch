# -*- coding: utf-8 -*-
"""Offline tests of SiteWatch (مراقب المواقع): a fake Telegram records what would be sent, and the network is closed.
No site is read, nothing is sent, state.json is not touched.   Run:  py -3 tests\\test_sitewatch.py"""
import argparse
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
        sent = self.tg.of('sendMessage')
        self.assertEqual([d['text'] for d in sent], ['x', 'y'])
        for d in sent:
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
        texts = [d for d in self.tg.of('sendMessage')]
        self.assertNotIn('parse_mode', texts[1])                       # refused as it is, then tried without formatting
        self.assertIn('ep-2', texts[1]['text'])
        del self.tg.fail['sendMessage']
        st = self.scan()
        self.assertEqual(st['seen']['anikoto'][0], self.ep(2)['key'])

    def test_only_what_did_not_arrive_is_sent_again(self):
        self.items['anikoto'] = [self.ep(1)]
        self.scan()
        # titles long enough for one message each
        new = [{'key': f'https://site.example/{n}', 'title': f'Name{n} ' + 'م' * 190, 'url': f'https://site.example/{n}?' + 'x' * 2500}
               for n in range(3)]
        self.items['anikoto'] = new[::-1] + [self.ep(1)]
        real = self.tg.__class__.__call__

        def tg(method, files=None, **d):
            j = real(self.tg, method, files, **d)
            return {'ok': False, 'description': 'no answer'} if method == 'sendMessage' and 'Name1' in d['text'] else j
        sw.tg = tg
        before = self.state_file()['checked']['anikoto']
        st = self.scan()
        self.assertEqual(len([d for d in self.tg.of('sendMessage') if 'Name' in d['text']]), 3)
        self.assertNotIn(new[1]['key'], st['seen']['anikoto'])
        self.assertIn(new[0]['key'], st['seen']['anikoto'])
        self.assertIn(new[2]['key'], st['seen']['anikoto'])
        self.assertEqual(st['checked']['anikoto'], before)
        sw.tg = self.tg
        st = self.scan()
        again = [d['text'] for d in self.tg.of('sendMessage') if 'Name' in d['text']]
        self.assertEqual(len(again), 1)
        self.assertIn('Name1', again[0])
        self.assertIn(new[1]['key'], st['seen']['anikoto'])

    def state_file(self):
        return json.loads(sw.STATE_PATH.read_text(encoding='utf-8'))

    def test_state_is_saved_after_each_site_that_sent(self):
        self.items = {'anikoto': [self.ep(1)], 'fitgirl': [self.ep(7)]}
        self.scan()
        self.items['anikoto'] = [self.ep(2), self.ep(1)]
        kept = sw.READERS['fake']

        def reader(src):
            if src['id'] == 'fitgirl':
                raise KeyboardInterrupt                                # the run is cut in the middle
            return kept(src)
        sw.READERS = {'fake': reader}
        with self.assertRaises(KeyboardInterrupt):
            self.scan()
        self.assertEqual(self.state_file()['seen']['anikoto'][0], self.ep(2)['key'])

    def test_a_channel_left_and_taken_again_sends_nothing_old(self):
        def vid(c, n):
            return {'key': f'v:{c}:{n}', 'title': f'{c}{n}', 'url': f'https://v.example/{c}{n}', 'group': c}
        subs, items = [], []

        def reader(src):
            src['_groups'] = list(subs)
            return [it for it in items if it['group'] in subs]
        sw.READERS = {'fake': reader}
        self.cfg['sources'] = self.cfg['sources'][:1]
        sw.CFG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding='utf-8')
        subs[:], items[:] = ['A', 'B'], [vid('A', 1), vid('B', 1)]
        self.assertEqual(self.scan()['groups']['anikoto'], ['A', 'B'])
        subs[:], items[:] = ['A'], [vid('A', 1), vid('B', 2), vid('B', 1)]
        self.assertEqual(self.scan()['groups']['anikoto'], ['A'])
        subs[:] = ['A', 'B']
        st = self.scan()
        self.assertEqual([d for d in self.tg.of('sendMessage')], [])      # what came out meanwhile is recorded only
        self.assertEqual(st['groups']['anikoto'], ['A', 'B'])
        items.insert(0, vid('B', 3))
        self.scan()
        self.assertEqual(len(self.tg.of('sendMessage')), 1)

    def test_a_burst_too_big_to_read_is_said_with_its_hours(self):
        self.items['anikoto'] = [self.ep(1)]
        self.scan()
        kept = sw.READERS['fake']

        def reader(src):
            if src['id'] == 'anikoto':
                src['_short'] = '2026-12-24T01:38:00+00:00'
            return kept(src)
        sw.READERS = {'fake': reader}
        self.scan()
        said = [d['text'] for d in self.tg.of('sendMessage') if 'فلم أقرأ' in d['text']]
        self.assertEqual(len(said), 1)
        self.assertRegex(said[0], r'بين \d\d/\d\d \d\d:\d\d و2[34]/12 \d\d:38')

    def test_a_silent_loss_is_said_once_and_its_return_too(self):
        self.items['anikoto'] = [self.ep(1)]
        kept, why = sw.READERS['fake'], ['']

        def reader(src):
            if why[0] is not None:
                sw.HEALTH['yt_subs'] = why[0]
            return kept(src)
        sw.READERS = {'fake': reader}
        said = []

        def scans(n):
            said.clear()
            for _ in range(n):
                self.scan()
                said.extend(d['text'] for d in self.tg.of('sendMessage') if 'سبب' in d['text'] or 'عادت' in d['text'])
        scans(1)
        why[0] = 'سبب'
        scans(2)
        self.assertEqual(said, [])
        scans(3)
        self.assertEqual(said, ['⚠️ سبب'])
        why[0] = None                                                  # not tried in this scan: nothing is known
        scans(1)
        self.assertEqual(said, [])
        why[0] = ''
        scans(2)
        self.assertEqual(said, ['✅ عادت قراءة اشتراكاتك في يوتيوب.'])

    def test_recent_of_zero_hours_is_refused(self):
        argv, sys.argv = sys.argv, ['sitewatch.py', '--recent', '0']
        err, sys.stderr = sys.stderr, open(os.devnull, 'w', encoding='utf-8')
        try:
            with self.assertRaises(SystemExit) as e:
                sw.main()
        finally:
            sys.stderr.close()
            sys.argv, sys.stderr = argv, err
        self.assertEqual(e.exception.code, 2)
        self.assertEqual(self.tg.calls, [])

    def test_recent_reads_back_as_far_as_was_asked(self):
        got = []

        def reader(src):
            got.append((src['pages_hours'], src['max_pages']))
            src['_short'] = src['id'] == 'fitgirl'
            return [dict(self.ep(1), date=datetime.now(timezone.utc).isoformat())]
        sw.READERS = {'fake': reader}
        sw.send_recent(24)
        self.assertEqual(got, [(24, sw.CATCH_UP_PAGES)] * 2)
        last = self.tg.of('sendMessage')[-1]['text']
        self.assertIn('انتهى: 2', last)
        self.assertIn('فالأقدم منها ناقص: ألعاب FitGirl', last)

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
        text, inside = sw.fmt_site(src, items)[0]
        self.assertEqual(inside, items)
        self.assertTrue(text.startswith('🌸 <b>أنمي فور أب</b> · 3 جديدة\n'))
        self.assertIn('Naruto</a> — الحلقات 3–5', text)

    def test_albums_fall_back_to_a_plain_list_without_photos(self):
        src = {'id': 'x', 'icon': '🎮', 'name': 'ألعاب FitGirl'}
        out = sw.site_albums(src, [{'key': 'a', 'title': 'Game One', 'url': 'https://g.example/1'}])
        self.assertEqual(len(out), 1)
        text, pics, plain, inside = out[0]
        self.assertEqual([it['key'] for it in inside], ['a'])
        self.assertEqual(pics, [])
        self.assertEqual(text, plain)
        self.assertTrue(text.startswith('🎮 <b>ألعاب FitGirl</b> · جديدٌ واحد\n• '))


    def test_a_long_list_with_encoded_links_is_cut_between_items(self):
        src = {'id': 'x', 'icon': '📡', 'name': 'ماي سيما'}
        items = [{'key': str(n), 'title': f'عمل {n}', 'url': f'https://a.example/{n}/' + '%D9%85' * 60} for n in range(30)]
        out = sw.site_albums(src, items)
        self.assertGreater(len(out), 1)
        self.assertEqual([it['key'] for o in out for it in o[3]], [str(n) for n in range(30)])
        for text, pics, plain, inside in out:
            self.assertLessEqual(len(text), 4096)
            sw.tg_post('1', text)
        for d in self.tg.of('sendMessage'):
            self.assertEqual(d['text'].count('<a '), d['text'].count('</a>'))

    def test_a_too_long_text_is_cut_at_a_line(self):
        sw.tg_post('1', '\n'.join(sw.a('https://a.example/', 'ن' * 200) for _ in range(40)))
        text = self.tg.of('sendMessage')[0]['text']
        self.assertEqual(text.count('<a '), text.count('</a>'))
        self.assertLessEqual(sw.seen_len(text), 4096)


class Answer:
    def __init__(self, body=b'', status=200, js=None):
        self.content, self.status_code, self.js, self.ok = body, status, js, status == 200
        self.text = body.decode('utf-8')

    def json(self):
        return self.js

    def raise_for_status(self):
        if self.status_code >= 400:
            raise sw.requests.HTTPError(str(self.status_code), response=self)


class Readers(Base):
    def feed(self, pages, per=10, every=1.0):
        """A feed of `pages` pages, `per` posts in each, one post every `every` hours."""
        asked = []

        def get(url, **k):
            n = int((re.search(r'paged=(\d+)', url) or [0, 1])[1])
            asked.append(n)
            if n > pages:
                return Answer(b'', 404)
            now = datetime.now(timezone.utc)
            its = ''.join(f'<item><guid>g{i}</guid><title>t{i}</title><link>https://a.example/{i}</link>'
                          f'<pubDate>{sw.html.escape((now - timedelta(hours=i * every)).isoformat())}</pubDate></item>'
                          for i in range((n - 1) * per, n * per))
            return Answer(f'<rss><channel>{its}</channel></rss>'.encode())
        sw.requests.get = get
        return asked

    def ago(self, h):
        return (datetime.now(timezone.utc) - timedelta(hours=h)).astimezone().isoformat(timespec='seconds')

    def test_after_an_outage_the_feed_is_read_back_to_the_last_good_check(self):
        asked = self.feed(50)
        src = {'id': 'x', 'url': 'https://a.example/feed/', 'pages_hours': 3}
        self.assertEqual(len(sw.read_rss(dict(src, _since=self.ago(1)))), 10)
        self.assertEqual(asked, [1])
        s = dict(src, _since=self.ago(48))
        self.assertGreaterEqual(len(sw.read_rss(s)), 49)
        self.assertNotIn('_short', s)
        s = dict(src, _since=self.ago(24 * 60))
        self.assertEqual(len(sw.read_rss(s)), sw.CATCH_UP_PAGES * 10)
        self.assertTrue(s['_short'] > self.ago(500))

    def test_a_burst_is_read_whole_and_an_old_one_is_not_warned_about(self):
        self.feed(30, every=0.001)                                   # 300 posts within minutes
        src = {'id': 'x', 'url': 'https://a.example/feed/', 'pages_hours': 3}
        s = dict(src, _since=self.ago(1))
        self.assertEqual(len(sw.read_rss(s)), 300)
        self.assertNotIn('_short', s)
        self.feed(90, every=0.001)
        s = dict(src, _since=self.ago(1))
        self.assertEqual(len(sw.read_rss(s)), 400)
        self.assertTrue(s['_short'])                                 # more than is read at once: said
        s = dict(src, _since=self.ago(0.2))
        sw.read_rss(s)
        self.assertNotIn('_short', s)                                # the next check meets the same burst: not said again

    def test_anikoto_counts_every_episode_since_the_last_check(self):
        def get(url, **k):
            return Answer(('<div id="list-items">' + ''.join(
                f'<div class="item"><a class="name" href="https://a.to/watch/{n}/ep-{e}">{n}</a><span class="ep-status sub">{e}</span></div>'
                for n, e in (('guan', 23), ('new', 4), ('same', 7))) + '</div>').encode())
        sw.requests.get = get
        out = sw.read_anikoto({'url': 'https://a.to/', '_known': {'/watch/guan#18', '/watch/guan#19', '/watch/same#7'}})
        self.assertEqual([i['key'].rsplit('/', 1)[1] for i in out], ['guan#23', 'guan#22', 'guan#21', 'guan#20', 'new#4', 'same#7'])
        self.assertIn('الحلقات 20–23', sw.fmt_site({'name': 'x'}, out[:4])[0][0])
        self.assertEqual(out[1]['url'], 'https://a.to/watch/guan/ep-22')

    def test_the_end_of_a_feed_is_not_an_error(self):
        self.feed(2)
        s = {'id': 'x', 'url': 'https://a.example/feed/', 'pages_hours': 500}
        self.assertEqual(len(sw.read_rss(s)), 20)
        self.assertNotIn('_short', s)

    def test_an_empty_answer_is_a_failed_check(self):
        sw.requests.get = lambda *a, **k: Answer(b'<rss><channel></channel></rss>')
        with self.assertRaises(ValueError):
            sw.read_rss({'url': 'https://a.example/feed/'})
        self.assertEqual(sw.read_rss({'url': 'https://a.example/feed/', 'empty_ok': True}), [])
        with self.assertRaises(ValueError):
            sw.read_anikoto({'url': 'https://a.example/'})

    def test_carateen_keeps_the_first_word_of_the_title(self):
        code = (ROOT / 'sitewatch.py').read_text(encoding='utf-8')
        pat = re.search(r"re\.sub\(r'(\^\(اليوم.+?)', '', text\)", code).group(1)
        for card, title in (('منذ ساعة بيل الطيّب', 'بيل الطيّب'), ('منذ 3 أيّام بيل الطيّب', 'بيل الطيّب'),
                            ('الأمس بيل الطيّب', 'بيل الطيّب'), ('2026-11-07 بيل', 'بيل')):
            self.assertEqual(re.sub(pat, '', card), title)


class YouTube(Base):
    KEYS = ('YT_CLIENT_ID', 'YT_CLIENT_SECRET', 'YT_REFRESH_TOKEN', 'YT_API_KEY', 'YT_SUBSCRIBER', 'YT_CHANNELS')

    def setUp(self):
        super().setUp()
        self.env = {k: os.environ.pop(k, None) for k in self.KEYS}
        sw._oauth.clear()
        sw.HEALTH.clear()

    def tearDown(self):
        for k, v in self.env.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        sw._oauth.clear()
        sw.HEALTH.clear()
        super().tearDown()

    def test_no_line_to_google_costs_the_buttons_only(self):
        os.environ.update(YT_CLIENT_ID='a', YT_CLIENT_SECRET='b', YT_REFRESH_TOKEN='c')

        def post(*a, **k):
            raise sw.requests.ConnectionError('down')
        sw.requests.post = post
        it = {'key': 'yt:video:abcdefghijk', 'title': 't', 'url': 'https://www.youtube.com/watch?v=abcdefghijk'}
        got = []
        lost = sw.send_new({}, {'id': 'youtube', 'name': 'يوتيوب', 'type': 'youtube'}, [it],
                           lambda to, t, **k: got.append(k['markup']) or True)
        self.assertEqual((lost, got), (set(), [None]))
        self.assertIn('إذن حسابك', sw.HEALTH['yt_token'])
        sw._oauth.clear()
        sw.requests.post = lambda *a, **k: Answer(status=400, js={'error': 'invalid_grant'})
        self.assertEqual(sw.yt_token(), '')
        self.assertTrue(sw.HEALTH['yt_token'])
        sw._oauth.clear()
        sw.requests.post = lambda *a, **k: Answer(js={'access_token': 'T'})
        self.assertEqual(sw.yt_token(), 'T')
        self.assertEqual(sw.HEALTH['yt_token'], '')

    def test_the_old_list_of_channels_is_not_used_in_silence(self):
        old, new = 'UC' + 'a' * 22, 'UC' + 'b' * 22
        os.environ.update(YT_API_KEY='k', YT_SUBSCRIBER='UC' + 'm' * 22, YT_CHANNELS=old)
        saved = sw.yt_subscriptions, sw.yt_api
        sw.yt_api = lambda cid, key, n=15: [{'key': f'yt:video:{cid}', 'title': 't', 'url': 'u', 'author': 'x'}]
        try:
            def refused(who, key):
                raise RuntimeError('API HTTP 403 subscriptionForbidden')
            sw.yt_subscriptions = refused
            src = {'id': 'youtube'}
            self.assertEqual([x['group'] for x in sw.read_youtube(src)], [old])
            self.assertNotIn('_groups', src)
            self.assertIn('اشتراكاتك', sw.HEALTH['yt_subs'])
            sw.yt_subscriptions = lambda who, key: [new]
            self.assertEqual([x['group'] for x in sw.read_youtube(src)], [new])
            self.assertEqual((src['_groups'], sw.HEALTH['yt_subs']), ([new], ''))
        finally:
            sw.yt_subscriptions, sw.yt_api = saved


class Naming(unittest.TestCase):
    """One naming system: «مراقب المواقع», «تيليغرام», topic «عامّ»; no leftovers of the old names."""
    BAD = ['تيلغرام', 'بوت المواقع', 'My Works', 'My Programs', 'Arabic Series & Movies', 'فاحص التحديثات']

    def files(self):
        # only what git publishes: an ignored file on this computer is not in the public repo
        names = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=ROOT,
                               capture_output=True, check=True).stdout.decode('utf-8').split('\0')
        self.assertIn('sitewatch.py', names)
        for p in (ROOT / n for n in names if n):
            if p.is_file() and p.name != 'state.json' and p.parent.name != 'tests' and p.suffix in (
                    '.py', '.md', '.json', '.yml', '.gs', '.cmd', '.txt'):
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
        self.assertLess(wf.index('git push -q origin HEAD:main'), wf.index('curl -fsS -m 10 "$HEALTHCHECK_URL"'),
                        'the heartbeat goes after the state is saved')


if __name__ == '__main__':
    unittest.main(verbosity=1)
