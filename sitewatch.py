# -*- coding: utf-8 -*-
"""
SiteWatch — يفحص المواقع التي تتابعها، ويرسل جديدها إلى بوت تيلغرام واحد.

  python sitewatch.py            فحص وإرسال (يحفظ ما أرسله في state.json)
  python sitewatch.py --dry      فحص بلا إرسال وبلا حفظ: يطبع ما كان سيُرسل
  python sitewatch.py --probe    يجرّب كلّ مصدر (والمعطّلة أيضًا) ويطبع ما وجد، بلا إرسال ولا حفظ
  python sitewatch.py --test     رسالة اختبار فقط

المصادر في config.public.json. والأسرار من متغيّرات البيئة:
  TELEGRAM_TOKEN و TELEGRAM_CHAT_ID  البوت والمحادثة
  YT_API_KEY                         مفتاح YouTube Data API
  YT_SUBSCRIBER                      رابط قناتك: تؤخذ القنوات من اشتراكاتك العامّة، فتتحدّث وحدها
  YT_CHANNELS                        احتياط: معرّفات قنوات (UC...)، إن لم تُقرأ الاشتراكات
  YT_CLIENT_ID و YT_CLIENT_SECRET و YT_REFRESH_TOKEN
                                     إذنك لحسابك في يوتيوب (auth_youtube.py): أزرار «أضف إلى قائمة» تحت كلّ فيديو
  MAL_CLIENT_ID و TMDB_API_KEY       موضوع «My Works»: واجهتا MyAnimeList وTMDB
  MYWORKS                            صورة قائمتيك في IMDb وما يُتابع منها (JSON، يبنيه myworks_build.py)
  GITHUB_TOKEN                       اختياريّ: يرفع حدّ طلبات واجهة GitHub
"""
import argparse
import hashlib
import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
CFG_PATH = ROOT / 'config.public.json'
STATE_PATH = ROOT / 'state.json'
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/131.0 Safari/537.36',
      'Accept-Language': 'ar,en;q=0.8'}
KEEP_KEYS = 600          # ما يُحفظ من مفاتيح كلّ مصدر
MAX_SINGLE = 10          # إن زاد جديد يوتيوب على هذا (أو max_single) جُمع كرسائل المواقع
FAIL_ALERT = 3           # تنبيه بعد هذا العدد من الإخفاقات المتتالية
MAX_PLAYLISTS = 8        # أقصى عدد أزرار القوائم تحت الفيديو


class Blocked(Exception):
    """الموقع ردّ بصفحة حماية (Cloudflare ونحوه) لا بمحتواه."""


def get(url, **kw):
    r = requests.get(url, headers={**UA, **kw.pop('headers', {})}, timeout=kw.pop('timeout', 40), **kw)
    if r.status_code in (403, 503) and ('Just a moment' in r.text or 'challenge' in r.text.lower()):
        raise Blocked(f'HTTP {r.status_code}: صفحة حماية')
    r.raise_for_status()
    return r


def clean(t):
    return re.sub(r'\s+', ' ', html.unescape(t or '')).strip()


def title_key(t):
    """مفتاح العنصر من عنوانه (key: title): للموقع الذي يبدّل رقم رابط العمل نفسه (لاروزا)، فلا يُعدّ العمل جديدًا
    برقمه الجديد. يُهمل التشكيل وصور الألف والياء والتاء وعلامات الترقيم والمسافات، فلا يفرّق بين كتابتين للعنوان."""
    t = re.sub('[' + chr(0x64b) + '-' + chr(0x65f) + chr(0x670) + chr(0x640) + ']', '', (t or '').lower())     # التشكيل والتطويل
    t = t.translate(str.maketrans('أإآىة', 'اااي' + 'ه'))
    return 't:' + re.sub(r'[\W_]+', ' ', t).strip()


def utc(t):
    """تاريخ النشر بتوقيت UTC بصيغة ISO، من أيّ صيغةٍ شائعة؛ أو '' إن لم يُعرف."""
    t = clean(t)
    if not t:
        return ''
    try:
        d = datetime.fromisoformat(t.replace('Z', '+00:00').replace(' ', 'T', 1))
    except ValueError:
        try:
            d = parsedate_to_datetime(t)
        except (TypeError, ValueError):
            return ''
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).isoformat(timespec='seconds')


# ------------------------------------------------------------------ أنواع المصادر
# كلّ قارئ يعيد قائمة عناصر، الأحدث أوّلًا: {'key', 'title', 'url'}، و'date' (UTC) إن كان للموقع تاريخ نشر.

def rss_page(url):
    root = ET.fromstring(get(url).content)
    out = []
    for it in root.iter('item'):
        link = clean(it.findtext('link'))
        out.append({'key': clean(it.findtext('guid')) or link,
                    'title': clean(it.findtext('title')), 'url': link, 'date': utc(it.findtext('pubDate')),
                    'cats': [clean(c.text).lower() for c in it.findall('category') if c.text]})
    A = '{http://www.w3.org/2005/Atom}'
    for it in root.iter(A + 'entry'):
        a = it.find(A + 'link')
        link = a.get('href') if a is not None else ''
        out.append({'key': clean(it.findtext(A + 'id')) or link, 'title': clean(it.findtext(A + 'title')),
                    'url': link, 'author': clean(it.findtext(f'{A}author/{A}name')),
                    'date': utc(it.findtext(A + 'published') or it.findtext(A + 'updated'))})
    return out


def read_rss(src):
    """خلاصة RSS أو Atom. ومعها اختياريًّا:
    pages_hours: تُقرأ صفحات الخلاصة الأقدم (?paged=2…) حتّى تبلغ ما نُشر قبل هذه الساعات، فلا يضيع ما يُنشر دفعةً
                 واحدة أكثر من صفحة (حتّى max_pages صفحات).
    series_list: صفحةٌ فيها أسماء المسلسلات المطلوبة (مثل قائمة الكرتون في WCO)، فلا يبقى إلّا ما تصنيفه منها.
    extra_urls: خلاصاتٌ أخرى تُضمّ إليها، و{year} فيها السنة الحاليّة (مثل تصنيف «مسلسلات رمضان» لكلّ سنة).
                والتي لا توجد بعد (404) تُتخطّى."""
    def feed(url):
        out = rss_page(url)
        if src.get('pages_hours'):
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=src['pages_hours'])).isoformat()
            sep = '&' if '?' in url else '?'
            for n in range(2, src.get('max_pages', 10) + 1):
                dates = [it['date'] for it in out if it.get('date')]
                if not dates or min(dates) < cutoff:
                    break
                more = rss_page(f"{url}{sep}paged={n}")
                if not more:
                    break
                out += more
        return out

    out = feed(src['url'])
    for u in src.get('extra_urls', []):
        try:
            out += feed(u.format(year=datetime.now().year))
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code != 404:
                raise
    if src.get('extra_urls'):
        out.sort(key=lambda it: it.get('date', ''), reverse=True)
    if src.get('series_list'):
        h = get(src['series_list']).text
        want = {clean(t).lower() for t in re.findall(r'<li><a href="/anime/[^"]+" title="([^"]+)"', h)}
        if not want:
            raise ValueError('قائمة المسلسلات فارغة')
        out = [it for it in out if any(c in want for c in it.get('cats', []))]
    seen = set()
    return [seen.add(it['key']) or it for it in out if it['key'] not in seen]


def read_anikoto(src):
    """صفحة الفرز في anikoto: كلّ عملٍ بعدد حلقاته المترجمة؛ والجديد حلقةٌ زادت."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(get(src['url']).text, 'html.parser')
    out = []
    for item in soup.select('#list-items .item'):
        a = item.select_one('a.name')
        sub = item.select_one('.ep-status.sub')
        if not a or not a.get('href'):
            continue
        base = a['href'].rsplit('/ep-', 1)[0]
        ep = clean(sub.get_text()) if sub else ''
        out.append({'key': f'{base}#{ep}', 'title': f'{clean(a.get_text())} — الحلقة {ep}' if ep else clean(a.get_text()),
                    'url': f'{base}/ep-{ep}' if ep.isdigit() else a['href']})
    return out


def read_carateen(src):
    """carateen يكتب صفحته بالجافاسكربت وبياناته مشفّرة، فيُقرأ بمتصفّح خفيّ: روابط الحلقات /watch/sp/<العمل>/<الحلقة>."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception:          # على الحاسوب بلا متصفّح Playwright: Chrome المثبّت
            b = p.chromium.launch(channel='chrome', headless=True)
        try:
            pg = b.new_page(locale='ar', user_agent=UA['User-Agent'])
            pg.goto(src['url'], timeout=60000, wait_until='networkidle')
            links = pg.eval_on_selector_all(
                'a[href*="/watch/"]', 'e => e.map(x => [x.href, x.innerText.replace(/\\s+/g, " ").trim()])')
        finally:
            b.close()
    out, seen = [], set()
    for href, text in links:
        # نصّ البطاقة يبدأ بتاريخ عرضها («الأمس»، «2026-11-07»…)، فيُحذف
        text = re.sub(r'^(اليوم|الأمس|أمس|منذ \S+( \S+)?|\d{4}-\d{2}-\d{2})\s+', '', text)
        if re.search(r'/watch/sp/\d+/\d+', href) and text and href not in seen:
            seen.add(href)
            out.append({'key': href, 'title': text, 'url': href})
    if not out:
        raise ValueError('لم أجد روابط حلقات في الصفحة')
    return out


def gh_get(path):
    hdr = {'Accept': 'application/vnd.github+json'}
    if os.environ.get('GITHUB_TOKEN'):
        hdr['Authorization'] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return get(f'https://api.github.com/{path}', headers=hdr).json()


BETA = re.compile(r'(?<![a-z])(?:alpha|beta|rc|pre|preview|prerelease|nightly|canary|dev|insiders?)(?![a-z])', re.I)


def beta(r):
    """هل الإصدار تجريبيّ: معلَّمٌ prerelease، أو في اسمه أو وسمه beta أو alpha أو rc وأمثالها."""
    return bool(r.get('prerelease') or BETA.search(f"{r.get('name') or ''} {r.get('tag_name') or ''}"))


def read_github_releases(src):
    """إصدارات المستودعات المميّزة بنجمة. والمستودع المميّز حديثًا تُسجَّل إصداراته الحاليّة بلا إرسال،
    والتجريبيّة تُسجَّل ولا تُرسل إن كان «stable_only»."""
    repos = gh_get(f"users/{src['user']}/starred?per_page=100")

    def releases(repo):
        rel = gh_get(f"repos/{repo['full_name']}/releases?per_page=5")
        return [{'key': f"{repo['full_name']}#{r['id']}", 'group': repo['full_name'],
                 'title': f"{repo['full_name']}: {clean(r.get('name') or r['tag_name'])}"
                          + (' (تجريبيّ)' if beta(r) else ''),
                 'url': r['html_url'], 'date': utc(r.get('published_at')),
                 'quiet': bool(src.get('stable_only') and beta(r))}
                for r in rel if not r.get('draft')]

    with ThreadPoolExecutor(6) as ex:
        out = [x for lst in ex.map(releases, repos) for x in lst]
    return sorted(out, key=lambda x: x['date'], reverse=True)


def yt_get(endpoint, key, **params):
    """طلبٌ إلى YouTube Data API. وكلّ طلبٍ وحدةٌ واحدة من الحصّة اليوميّة (10,000)."""
    r = requests.get(f'https://www.googleapis.com/youtube/v3/{endpoint}', timeout=30, params=dict(params, key=key))
    if r.status_code != 200:   # لا يُذكر الرابط، ففيه المفتاح
        try:
            why = r.json()['error']['errors'][0]['reason']
        except (ValueError, KeyError, IndexError):
            why = ''
        raise RuntimeError(f'API HTTP {r.status_code} {why}'.strip())
    return r.json()


_oauth = {}


def yt_token():
    """رمز دخولٍ إلى حسابك في يوتيوب من إذنك المحفوظ (YT_REFRESH_TOKEN)، أو '' إن لم يكن."""
    if 'tok' not in _oauth:
        _oauth['tok'] = ''
        cid, sec, ref = (os.environ.get(k, '').strip() for k in ('YT_CLIENT_ID', 'YT_CLIENT_SECRET', 'YT_REFRESH_TOKEN'))
        if cid and sec and ref:
            r = requests.post('https://oauth2.googleapis.com/token', timeout=30, data={
                'client_id': cid, 'client_secret': sec, 'refresh_token': ref, 'grant_type': 'refresh_token'})
            if r.ok:
                _oauth['tok'] = r.json()['access_token']
            else:   # لا يُطبع الردّ كلّه
                try:
                    why = r.json().get('error', '')
                except ValueError:
                    why = ''
                print(f'    إذن يوتيوب: HTTP {r.status_code} {why}'.rstrip())
    return _oauth['tok']


def yt_mine(method, endpoint, body=None, **params):
    """طلبٌ إلى YouTube Data API باسمك (لقوائم التشغيل)."""
    r = requests.request(method, f'https://www.googleapis.com/youtube/v3/{endpoint}', timeout=30, params=params,
                         json=body, headers={'Authorization': f'Bearer {yt_token()}'})
    if r.status_code != 200:
        try:
            why = r.json()['error']['errors'][0]['reason']
        except (ValueError, KeyError, IndexError):
            why = ''
        raise RuntimeError(f'HTTP {r.status_code} {why}'.strip())
    return r.json()


def my_playlists(cfg):
    """قوائم التشغيل التي لها أزرار: [(المعرّف، الاسم)]، أو [] بلا إذن. وplaylists في الإعدادات إمّا "all"
    (كلّ قوائم حسابك، فالقائمة التي تنشئها في يوتيوب يظهر زرّها وحده)، وإمّا أسماءٌ بعينها كما هي في يوتيوب."""
    if 'pl' not in _oauth:
        _oauth['pl'] = []
        names = cfg.get('playlists', 'all')
        if names and yt_token():
            have, page = {}, None
            try:
                while True:
                    j = yt_mine('GET', 'playlists', part='snippet', mine='true', maxResults=50,
                                **({'pageToken': page} if page else {}))
                    for it in j.get('items', []):
                        have.setdefault(it['snippet']['title'].strip(), it['id'])
                    page = j.get('nextPageToken')
                    if not page:
                        break
            except Exception as e:
                print(f'    قوائم التشغيل: تعذّرت قراءتها ({e})')
            for n in (list(have) if names == 'all' else names)[:MAX_PLAYLISTS]:
                if n in have:
                    _oauth['pl'].append((have[n], n))
                elif have:
                    print(f'    قوائم التشغيل: لا قائمة باسم «{n}» في حسابك')
    return _oauth['pl']


def yt_buttons(cfg, it):
    """أزرار «أضف إلى قائمة» تحت فيديو يوتيوب، أو None. والضغطات يعالجها كلّ دقيقة apps-script/Code.gs
    على حسابك في Google، لا هذا البرنامج."""
    if not it['key'].startswith('yt:video:'):
        return None
    vid = it['key'][9:]
    btns = [{'text': f'➕ {name}', 'callback_data': f'p:{pid}:{vid}'} for pid, name in my_playlists(cfg)
            if len(f'p:{pid}:{vid}'.encode()) <= 64]
    return {'inline_keyboard': [btns[i:i + 2] for i in range(0, len(btns), 2)]} if btns else None


def yt_subscriptions(who, key):
    """القنوات التي يشترك فيها صاحب القناة who (رابطها أو معرّفها UC… أو @اسمها)، وتلزم أن تكون اشتراكاته عامّة."""
    m = re.search(r'(UC[\w-]{22})', who)
    if m:
        me = m.group(1)
    else:
        h = re.search(r'@([\w.\-]+)', who)
        if not h:
            raise RuntimeError('YT_SUBSCRIBER ليس رابط قناة ولا معرّفها')
        found = yt_get('channels', key, part='id', forHandle='@' + h.group(1)).get('items', [])
        if not found:
            raise RuntimeError('لم أجد القناة المذكورة في YT_SUBSCRIBER')
        me = found[0]['id']
    ids, page = [], None
    while True:
        j = yt_get('subscriptions', key, part='snippet', channelId=me, maxResults=50, order='alphabetical',
                   **({'pageToken': page} if page else {}))
        ids += [it['snippet']['resourceId']['channelId'] for it in j.get('items', [])]
        page = j.get('nextPageToken')
        if not page:
            break
    if not ids:
        raise RuntimeError('قائمة الاشتراكات فارغة')
    return list(dict.fromkeys(ids))


def yt_api(cid, key):
    """آخر فيديوهات القناة: قائمة رفعها (UU…)."""
    j = yt_get('playlistItems', key, part='snippet', playlistId='UU' + cid[2:], maxResults=15)
    out = []
    for it in j.get('items', []):
        sn = it['snippet']
        vid = sn.get('resourceId', {}).get('videoId')
        if vid:
            out.append({'key': f'yt:video:{vid}', 'url': f'https://www.youtube.com/watch?v={vid}',
                        'title': clean(sn.get('title')), 'author': clean(sn.get('channelTitle')),
                        'date': utc(sn.get('publishedAt'))})
    return out


def read_youtube(src):
    """آخر فيديوهات كلّ قناةٍ تشترك فيها. القنوات من اشتراكاتك العامّة إن كان YT_SUBSCRIBER والمفتاح، فتتحدّث
    القائمة وحدها، وإلّا (أو إن تعذّرت قراءتها) فمن YT_CHANNELS. والفيديوهات من YouTube Data API إن كان المفتاح
    YT_API_KEY، وإلّا من خلاصة القناة العامّة (وهي تتعطّل عند يوتيوب من حينٍ لآخر).
    والقناة المضافة حديثًا تُسجَّل فيديوهاتها الحاليّة بلا إرسال."""
    key = os.environ.get('YT_API_KEY', '').strip()
    who = os.environ.get('YT_SUBSCRIBER', '').strip()
    ids = [c for c in re.split(r'[\s,;]+', os.environ.get('YT_CHANNELS', '')) if c.startswith('UC')]
    if who and key:
        try:
            ids = yt_subscriptions(who, key)
            print(f'    يوتيوب: {len(ids)} قناة من اشتراكاتك')
        except Exception as e:
            if not ids:
                raise
            print(f'    يوتيوب: تعذّرت قراءة اشتراكاتك ({e})، فالقنوات من YT_CHANNELS ({len(ids)})')
    if not ids:
        return None   # لا قنوات بعد: يُتخطّى المصدر

    def feed(cid):
        pos = ids.index(cid) + 1   # رقم القناة في القائمة، لا معرّفها: سجلّ التشغيل عامّ
        try:
            if key:
                items = yt_api(cid, key)
            else:
                items = read_rss({'url': f'https://www.youtube.com/feeds/videos.xml?channel_id={cid}'})
            return [dict(x, group=cid, vtitle=x['title'],
                         title=f"{x['author']}: {x['title']}" if x.get('author') else x['title'])
                    for x in items], None
        except Exception as e:
            return [], f'#{pos}: {e}'

    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(feed, ids))
    fails = [e for _, e in res if e]
    if len(fails) == len(ids):
        raise RuntimeError(f'كلّ القنوات أخفقت، أوّلها {fails[0]}')
    if fails:
        print(f'    يوتيوب: أخفقت {len(fails)} من {len(ids)} قناة (رقمها في القائمة): {fails[:20]}')
    return [x for lst, _ in res for x in lst]


def read_tvmaze(src):
    """حلقات مسلسلٍ عُرضت من TVmaze (بديل telepisodes المحجوب)."""
    show = get(f"https://api.tvmaze.com/shows/{src['show_id']}").json()
    eps = get(f"https://api.tvmaze.com/shows/{src['show_id']}/episodes").json()
    now = datetime.now(timezone.utc).isoformat()
    out = []
    for e in eps:
        if e.get('airstamp') and e['airstamp'] <= now:
            url = (src['episode_link'].format(season=e['season'], number=e.get('number') or 0)
                   if src.get('episode_link') else src.get('link') or e['url'])
            out.append({'key': str(e['id']), 'url': url, 'date': utc(e['airstamp']),
                        'img': ((e.get('image') or show.get('image') or {}).get('original')),
                        'title': f"{show['name']} S{e['season']:02d}E{(e.get('number') or 0):02d}: {clean(e['name'])} ({e['airdate']})"})
    return out[::-1]


def read_page_links(src):
    """صفحة عاديّة: روابطها التي تطابق نمطًا (pattern)، ومعها pages صفحةً إن ذُكرت.
    title_sel: إن ذُكر أُخذ العنوان من هذا العنصر داخل الرابط، لا من نصّ الرابط كلّه.
    title_attr: إن ذُكر أُخذ العنوان من سمة الرابط هذه (title مثلًا)، لا من نصّه.
    key: title: يُعرف العنصر بعنوانه لا برابطه (title_key)."""
    from bs4 import BeautifulSoup
    r = get(src['url'])
    soup = BeautifulSoup(r.text, 'html.parser')
    pat = re.compile(src.get('pattern', '.'))
    if not any(pat.search(a['href']) for a in soup.select('a[href]')):
        host = re.sub(r'^https?://([^/]+).*', r'\1', r.url)
        sample = list(dict.fromkeys(a['href'] for a in soup.select('a[href]') if host in a['href']))[-30:]
        raise ValueError(f'لا روابط تطابق النمط. العنوان: {clean(soup.title.string if soup.title else "")!r}، '
                         f'الرابط النهائيّ: {r.url}، الحجم: {len(r.text)}، أمثلة: {sample}')
    out, seen = [], set()
    by_title = src.get('key') == 'title'

    def collect(soup):
        n = 0
        for a in soup.select('a[href]'):
            href = a['href']
            if src.get('title_attr'):
                text = clean(a.get(src['title_attr']))
            elif src.get('title_sel'):
                el = a.select_one(src['title_sel'])
                text = clean(el.get_text()) if el else ''
            else:
                text = clean(a.get_text())
            key = title_key(text) if by_title else href
            if pat.search(href) and text and key not in seen:
                seen.add(key)
                out.append({'key': key, 'title': text, 'url': href})
                n += 1
        return n

    collect(soup)
    if not out:     # روابط تطابق النمط لكن بلا عنوان (تغيّر شكل الصفحة): فحصٌ متعذّر، لا «لا جديد»
        raise ValueError(f'روابط تطابق النمط لكن بلا عنوان (title_sel={src.get("title_sel")!r}, title_attr={src.get("title_attr")!r})، فلعلّ شكل الصفحة تغيّر')
    # pages: صفحاتٌ تالية تُقرأ أيضًا (url/page/2/ …)، فلا يضيع ما يُنشر دفعةً واحدة أكثر من صفحة
    for n in range(2, src.get('pages', 1) + 1):
        try:
            nxt = BeautifulSoup(get(f"{src['url'].rstrip('/')}/page/{n}/").text, 'html.parser')
        except Exception as e:
            print(f"    {src['id']}: الصفحة {n}: {e}")
            break
        if not collect(nxt):
            break
    return out


def read_stardima(src):
    """ستارديما: صفحة «الجديد» فيها آخر حلقةٍ من كلّ عمل فقط. فالبطاقة الجديدة تُفتح صفحتها لمعرفة موسمها،
    ثمّ تُؤخذ من قائمة حلقات الموسم (/series/season/<id>) كلّ حلقةٍ بعد آخر حلقةٍ معروفة من العمل،
    فلا يضيع ما نُشر من حلقاتٍ عدّة بين فحصين. وفي أوّل فحص (لا معروف) تكفي البطاقات."""
    cards = read_page_links(src)
    known = src.get('_known') or set()
    if not known:
        return cards
    out = []
    for card in cards:
        m = re.search(r'/tvshow/([^/]+)/play/(\d+)$', card['url'])
        if not m or same(card['key']) in known:
            out.append(card)
            continue
        show = m.group(1)
        mine = {int(x) for k in known for x in re.findall(rf'/tvshow/{re.escape(show)}/play/(\d+)$', k)}
        try:
            sid = re.search(r'data-initial-season-id="(\d+)"', get(card['url']).text).group(1)
            base = re.sub(r'^(https?://[^/]+).*', r'\1', card['url'])
            eps = get(f'{base}/series/season/{sid}', headers={'Accept': 'application/json',
                                                              'X-Requested-With': 'XMLHttpRequest'}).json()['episodes']
        except Exception as e:
            print(f"    stardima: تعذّرت قائمة حلقات {card['title']}: {type(e).__name__}، فتُرسل البطاقة وحدها")
            out.append(card)
            continue
        ids = [e['id'] for e in eps]
        last = max((i for i, x in enumerate(ids) if x in mine), default=-1)
        name = re.sub(r'\s*-\s*حلقة\s*\d+\s*$', '', card['title'])
        new = [e for e in eps[last + 1:] if e['id'] <= int(m.group(2))][-100:] or [None]
        for e in reversed(new):          # الأحدث أوّلًا، كترتيب الصفحة
            if e is None:
                out.append(card)
                continue
            url = re.sub(r'/play/\d+$', f"/play/{e['id']}", card['url'])
            out.append({'key': url, 'title': f"{name} - حلقة {e['episode_number']}", 'url': url})
    return out


# ------------------------------------------------------------------ My Works (أنمي، أفلام، مسلسلات)
# لا يعرف موقعٌ واحدٌ كلّ ما يتّصل بسلاسلك، فهي ثلاثة مصادر في موضوعٍ واحد:
#   mal_relations  أنمي أُعلن أو يُعرض الآن، مرتبطٌ في MAL بعملٍ في قائمتك وليس هو فيها
#   tmdb_works     جزءٌ جديد في سلسلة أفلامٍ عندك، أو موسمٌ جديد لمسلسلٍ عندك (TMDB)
#   wd_spinoffs    عملٌ فرعيّ أو تتمّة أو عملٌ من عالم عملٍ عندك (Wikidata)
# وقائمتا IMDb خاصّتان لا تُقرآن من الخوادم، فصورتها في السرّ MYWORKS (JSON، يبنيه myworks_build.py).
# والمستودع عامّ، فمفاتيح المصدرين الأخيرين في state.json مموّهة (hash)، ولا تُطبع عناوينها في السجلّ («private»).

def myworks():
    raw = os.environ.get('MYWORKS', '').strip()
    return json.loads(raw) if raw else None


def hide(salt, raw):
    return 'h:' + hashlib.sha256(f'{salt}:{raw}'.encode()).hexdigest()[:16]


def host(url):
    return re.sub(r'^https?://([^/]+).*$', r'\1', url)


def jget(url, params=None, headers=None, tries=3):
    """طلب JSON لا يضع الرابط في رسالة الخطأ: فيه مفتاح TMDB، والسجلّ عامّ."""
    err = ''
    for n in range(tries):
        try:
            r = requests.get(url, params=params, headers={**UA, **(headers or {})}, timeout=40)
        except requests.RequestException as e:
            err = type(e).__name__
        else:
            if r.status_code == 200:
                return r.json()
            err = f'HTTP {r.status_code}'
            if r.status_code == 404:
                break
            if r.status_code == 429:
                time.sleep(min(int(r.headers.get('Retry-After') or 5), 60))
        time.sleep(2 + 3 * n)
    raise RuntimeError(f'{host(url)}: {err}')


MAL_REL = {'sequel': 'تتمّة «{}»', 'prequel': 'سابقة «{}»', 'side_story': 'قصّةٌ جانبيّة من «{}»',
           'spin_off': 'عملٌ فرعيّ من «{}»', 'alternative_version': 'نسخةٌ أخرى من «{}»',
           'alternative_setting': 'من عالم «{}»', 'summary': 'ملخّص «{}»', 'parent_story': 'أصل «{}»',
           'full_story': 'القصّة الكاملة لـ«{}»', 'other': 'مرتبطٌ بـ«{}»'}
MAL_TYPE = {'tv': 'مسلسل', 'movie': 'فيلم', 'ova': 'OVA', 'ona': 'ONA', 'special': 'حلقةٌ خاصّة',
            'tv_special': 'حلقةٌ خاصّة'}


def when_ar(d, film=False):
    if not d:
        return 'لم يُحدَّد موعده'
    soon = d > datetime.now().strftime('%Y-%m-%d')
    return (('يُعرض ' if soon else 'عُرض ') if film else ('يبدأ ' if soon else 'بدأ ')) + d


def read_mal_relations(src):
    """أنمي «قادم» (ترتيب upcoming في MAL) أو من الموسمين الحاليّ والقادم، ليس في قائمتك، وفي روابطه عملٌ منها.
    الروابط لا تأتي إلّا من صفحة العمل (طلبٌ لكلّ عمل)، فيُسجَّل غير المرتبط «quiet» ويُعاد فحصه كلّ 7 أيّام
    (فقد يُربط بعد إعلانه)، وفي كلّ فحصٍ max_details صفحةً على الأكثر، وما بقي ففي الفحص التالي."""
    cid = os.environ.get('MAL_CLIENT_ID', '').strip()
    if not cid:
        return None
    H = {'X-MAL-CLIENT-ID': cid}
    api = 'https://api.myanimelist.net/v2'

    def pages(url, params):
        out = []
        while url:
            j = jget(url, params, H)
            out += [d['node'] for d in j.get('data', [])]
            url, params = j.get('paging', {}).get('next'), None
            time.sleep(0.5)
        return out

    mine = {a['id'] for a in pages(f"{api}/users/{src['user']}/animelist", {'limit': 1000, 'nsfw': 'true'})}
    if not mine:
        raise RuntimeError('قائمة MAL فارغة')
    f = {'fields': 'start_date,media_type,alternative_titles', 'nsfw': 'true'}
    cands = pages(f'{api}/anime/ranking', {'ranking_type': 'upcoming', 'limit': 500, **f})
    now = datetime.now(timezone.utc)
    seasons = ['winter', 'spring', 'summer', 'fall']
    for k in (0, 3):
        m = now.month - 1 + k
        cands += pages(f"{api}/anime/season/{now.year + m // 12}/{seasons[(m % 12) // 3]}", {'limit': 500, **f})
    known = src.get('_known') or set()
    budget, day = src.get('max_details', 80), now.toordinal()
    out, done = [], set()
    for a in cands:
        i = a['id']
        if i in mine or i in done or a.get('media_type') in ('music', 'pv', 'cm'):
            continue
        done.add(i)
        hit, quiet = f'mal:{i}', f'mal-q:{i}:{(day + i) // 7}'
        title = (a.get('alternative_titles') or {}).get('en') or a['title']
        if hit in known:
            out.append({'key': hit, 'url': f'https://myanimelist.net/anime/{i}', 'title': title})
            continue
        if quiet in known:
            out.append({'key': quiet, 'url': '', 'title': title, 'quiet': True})
            continue
        if budget <= 0:
            continue
        budget -= 1
        d = jget(f'{api}/anime/{i}', {'fields': 'related_anime'}, H)
        time.sleep(0.5)
        rel = [r for r in d.get('related_anime', []) if r['node']['id'] in mine and r['relation_type'] in MAL_REL]
        if not rel:
            out.append({'key': quiet, 'url': '', 'title': title, 'quiet': True})
            continue
        r = min(rel, key=lambda r: list(MAL_REL).index(r['relation_type']))
        kind = MAL_TYPE.get(a.get('media_type'))
        out.append({'key': hit, 'url': f'https://myanimelist.net/anime/{i}',
                    'title': f"{title}{f' ({kind})' if kind else ''} — "
                             f"{MAL_REL[r['relation_type']].format(r['node']['title'])}"
                             f" · {when_ar(a.get('start_date'), a.get('media_type') == 'movie')}"})
    return out


def read_tmdb_works(src):
    """أجزاء سلاسل الأفلام (col) ومواسم المسلسلات (tv) التي في MYWORKS، من TMDB.
    كلّ سلسلةٍ مجموعة (group)، فما يُضاف إلى MYWORKS لاحقًا يُسجَّل أوّل مرّةٍ بلا إرسال."""
    key, w = os.environ.get('TMDB_API_KEY', '').strip(), myworks()
    if not key or not w:
        return None
    salt, api = w['salt'], 'https://api.themoviedb.org/3'
    poster = lambda path: f'https://image.tmdb.org/t/p/w500{path}' if path else None   # صفحات TMDB محميّة، فالصورة من بياناته

    def col(c):
        j = jget(f'{api}/collection/{c}', {'api_key': key})
        out = []
        for p in j.get('parts', []):
            d = p.get('release_date') or ''
            out.append({'key': hide(salt, f"m:{p['id']}"), 'group': hide(salt, f'c:{c}'),
                        'url': f"https://www.themoviedb.org/movie/{p['id']}",
                        'img': poster(p.get('poster_path')),
                        'title': f"{p.get('title', '')}{f' ({d[:4]})' if d else ''} (فيلم) — "
                                 f"جزءٌ في «{j.get('name', '')}» · {when_ar(d, True)}"})
        return out

    def tv(t):
        j = jget(f'{api}/tv/{t}', {'api_key': key})
        return [{'key': hide(salt, f"s:{t}:{s['season_number']}"), 'group': hide(salt, f't:{t}'),
                 'url': f"https://www.themoviedb.org/tv/{t}/season/{s['season_number']}",
                 'img': poster(s.get('poster_path') or j.get('poster_path')),
                 'title': f"{j.get('name', '')} (مسلسل) — الموسم {s['season_number']} · {when_ar(s.get('air_date'))}"}
                for s in j.get('seasons', []) if s.get('season_number')]

    jobs = [(col, c) for c in w.get('col', [])] + [(tv, t) for t in w.get('tv', [])]
    out, fails = [], 0
    with ThreadPoolExecutor(6) as ex:
        for res in ex.map(lambda job: _try(*job), jobs):
            if res is None:
                fails += 1
            else:
                out += res
    if fails > len(jobs) // 4:
        raise RuntimeError(f'أخفق {fails} من {len(jobs)} طلبًا')
    if fails:       # سلسلةٌ حُذفت من TMDB أو تعثّر طلبها: لا يُسقط الباقي (وما فاته يصل في الفحص التالي)
        print(f'    TMDB: أخفق {fails} من {len(jobs)}')
    return out


def _try(fn, arg):
    try:
        return fn(arg)
    except Exception:
        return None


WD_API = 'https://www.wikidata.org/w/api.php'
WD_UA = {'User-Agent': 'SiteWatch/1.0 (https://github.com/abomhmmod/sitewatch)'}
WD_FILM = {'Q11424', 'Q202866', 'Q506240', 'Q24869', 'Q229390', 'Q93204', 'Q1261214', 'Q24862', 'Q17517379',
           'Q5398426', 'Q117467246', 'Q1259759', 'Q526877', 'Q581714', 'Q15416', 'Q21198342'}
WD_TV = {'Q5398426', 'Q117467246', 'Q1259759', 'Q526877', 'Q15416', 'Q581714'}
WD_SHORT = {'Q17517379', 'Q24862'}
WD_ANIME = {'Q63952888', 'Q20650540', 'Q1107', 'Q220898', 'Q100269041', 'Q1047299'}
WD_ADULT = {'Q185529', 'Q1414131', 'Q2412161'}


WD_BUSY = ('cirrussearch-too-busy-error', 'maxlag')
WD_WAIT = {'left': 0}       # ما بقي من الانتظار في هذا الفحص (ثوانٍ)؛ يملؤه read_wd_spinoffs


def wd(**p):
    """طلبٌ إلى Wikidata، بلا maxlag: فهو قراءةٌ لا كتابة، وmaxlag في Wikidata يدخل فيه تأخّرُ خدمة الاستعلام
    فيبقى عاليًا ساعاتٍ (أسقط ثلاثة فحوصٍ على GitHub في 2026-11-18). وإن ردّ أنّ البحث مزدحم
    («cirrussearch-too-busy-error») انتُظر ثمّ أُعيد؛ وللانتظار كلّه في الفحص الواحد حدٌّ، فإن نفد سقط الفحص
    وأُعيد في الساعة التالية."""
    p.update(format='json')
    for n in range(6):
        j = jget(WD_API, p, WD_UA)
        code = j.get('error', {}).get('code')
        if code not in WD_BUSY:
            if code:
                raise RuntimeError(f'wikidata: {code}')
            time.sleep(0.3)     # Wikidata يردّ 429 مع الطلبات المتوازية، فهي متتابعة
            return j
        pause = 10 * (n + 1)
        if WD_WAIT['left'] < pause:
            break
        WD_WAIT['left'] -= pause
        time.sleep(pause)
    raise RuntimeError(f'wikidata: {code}')


def wd_search(expr):
    out, off = [], 0
    while off is not None and off < 2000:
        j = wd(action='query', list='search', srsearch=expr, srlimit=500, sroffset=off, srnamespace=0)
        out += [h['title'] for h in j['query']['search']]
        off = j.get('continue', {}).get('sroffset')
    return out


def wd_entities(qids):
    res, qids = {}, sorted(set(qids))
    for n in range(0, len(qids), 50):
        res.update(wd(action='wbgetentities', ids='|'.join(qids[n:n + 50]), props='claims|labels',
                      languages='ar|en').get('entities', {}))
    return res


def wd_vals(e, p):
    out = []
    for c in (e or {}).get('claims', {}).get(p, []):
        v = c['mainsnak'].get('datavalue', {}).get('value')
        if isinstance(v, dict) and 'id' in v:
            out.append(v['id'])
        elif isinstance(v, dict) and 'time' in v:
            out.append(v['time'][1:11])
        elif isinstance(v, str):
            out.append(v)
    return out


def wd_label(e, q):
    lab = (e or {}).get('labels', {})
    return (lab.get('ar') or lab.get('en') or {}).get('value', q)


def read_wd_spinoffs(src):
    """أعمالٌ مرتبطة بأعمالك (q في MYWORKS) في Wikidata: عملٌ مشتقّ (P4969) أو مبنيّ عليه (P144) من البلد نفسه،
    أو تتمّة (P155/P156، لا بين مسلسلات: هي هناك جيران الموعد)، أو عضوٌ في امتيازه (P8345) أو سلسلته (P179).
    الأنمي يتولّاه MAL، والحلقات والألعاب وما في قائمتيك تُسجَّل «quiet» فلا تُرسل ولا يُعاد جلبها."""
    w = myworks()
    if not w:
        return None
    WD_WAIT['left'] = int(src.get('max_wait', 600))
    salt, known = w['salt'], src.get('_known') or set()
    imdb = {f'tt{i:07d}' for i in w['imdb']}
    bad = {f'Q{i}' for i in w.get('bad', [])}
    mine_q = [f'Q{i}' for i in w['q']]
    mine = wd_entities(mine_q)
    via = {}            # المرشّح ← [(عملك، نوع الصلة، المجموعة)]
    groups = {}         # امتيازٌ أو سلسلة ← أعمالك فيه
    for q, e in mine.items():
        for x in wd_vals(e, 'P4969'):
            via.setdefault(x, []).append((q, 'derivative', ''))
        for x in wd_vals(e, 'P156') + wd_vals(e, 'P155'):
            via.setdefault(x, []).append((q, 'follows', ''))
        for g in wd_vals(e, 'P8345') + wd_vals(e, 'P179'):
            if g not in bad:
                groups.setdefault(g, set()).add(q)
    hits = set()
    gl = sorted(groups)
    for prop, targets, per in (('P144', mine_q, 20), ('P155', mine_q, 20), ('P8345', gl, 10), ('P179', gl, 10)):
        for n in range(0, len(targets), per):
            hits |= set(wd_search('haswbstatement:' + '|'.join(f'{prop}={x}' for x in targets[n:n + per])))
    cands = (set(via) | hits) - set(mine)
    keys = {q: hide(salt, f'q:{q}') for q in cands}
    if not known:       # أوّل فحص: كلّه قديمٌ يُسجَّل بلا إرسال، فلا تُجلب عناصره (نحو 200 طلب)
        return [{'key': k, 'url': '', 'title': '', 'quiet': True} for k in keys.values()]
    # ما سُجّل من قبل لا يُجلب ثانيةً
    out = [{'key': keys[q], 'url': '', 'title': '', 'quiet': True} for q in cands if keys[q] in known]
    for q, e in wd_entities([q for q in cands if keys[q] not in known]).items():
        if q not in keys:       # تحويلةٌ إلى عنصرٍ آخر
            continue
        p31 = set(wd_vals(e, 'P31'))
        ids = [i for i in wd_vals(e, 'P345') if i.startswith('tt')]
        name = wd_label(e, q)
        why = list(via.get(q, []))
        why += [(s, 'derivative', '') for s in wd_vals(e, 'P144') if s in mine]
        why += [(s, 'follows', '') for s in wd_vals(e, 'P155') + wd_vals(e, 'P156') if s in mine]
        why += [(s, 'group', g) for g in wd_vals(e, 'P8345') + wd_vals(e, 'P179') for s in groups.get(g, ())]
        ok = []
        for s, kind, g in why:
            se = mine.get(s)
            if kind == 'derivative' and set(wd_vals(e, 'P495')) & set(wd_vals(se, 'P495')):
                ok.append(s)
            elif kind == 'follows' and not (p31 & WD_TV) and not (set(wd_vals(se, 'P31')) & WD_TV):
                ok.append(s)
            elif kind == 'group' and not (p31 & WD_SHORT and len(groups.get(g, ())) > 40):
                ok.append(s)
        dull = (not ok or not p31 & WD_FILM or p31 & WD_ANIME or set(wd_vals(e, 'P136')) & WD_ADULT
                or re.search(r'\bXXX\b|porn', name, re.I) or set(ids) & imdb)
        date = min(wd_vals(e, 'P577') + wd_vals(e, 'P580') or [''])
        date = re.sub(r'(-00)+$', '', date)
        kind = 'مسلسل' if p31 & WD_TV else 'فيلمٌ قصير' if p31 & WD_SHORT else 'فيلم'
        out.append({'key': keys[q], 'quiet': bool(dull),
                    'url': f'https://www.imdb.com/title/{ids[0]}/' if ids else f'https://www.wikidata.org/wiki/{q}',
                    'title': f"{name} ({kind}) — من عالم «{wd_label(mine.get(ok[0]), ok[0]) if ok else ''}»"
                             f" · {when_ar(date, not p31 & WD_TV)}"})
    return out


READERS = {'rss': read_rss, 'anikoto': read_anikoto, 'carateen': read_carateen,
           'github_releases': read_github_releases, 'youtube': read_youtube, 'tvmaze': read_tvmaze,
           'page_links': read_page_links, 'stardima': read_stardima,
           'mal_relations': read_mal_relations, 'tmdb_works': read_tmdb_works, 'wd_spinoffs': read_wd_spinoffs}


# ------------------------------------------------------------------ تيلغرام

def tg(method, files=None, **data):
    """طلبٌ إلى واجهة تيلغرام، مع الانتظار إن طلبت ذلك (429). وfiles: ملفّاتٌ تُرفع معه ({الاسم: (اسم الملفّ، بايتات)})."""
    token = os.environ['TELEGRAM_TOKEN']
    data = {k: json.dumps(v) if isinstance(v, (dict, list, bool)) else v for k, v in data.items()}
    for _ in range(5):
        try:
            j = requests.post(f'https://api.telegram.org/bot{token}/{method}', timeout=90 if files else 30,
                              data=data, files=files).json()
        except Exception as e:
            print(f'{method}:', e)
            time.sleep(5)
            continue
        ra = (j.get('parameters') or {}).get('retry_after')
        if j.get('ok') or not ra:
            return j
        time.sleep(ra + 1)
    return {'ok': False, 'description': 'لم يُرسل بعد عدّة محاولات'}


def tg_post(chat, text, preview=False, markup=None, silent=False, thread=None, photo=None, album=None, fallback=None):
    """رسالةٌ إلى محادثة، أو إلى موضوعٍ فيها؛ ويعيد ردّ تيلغرام كما هو.
    ومع photo (رابط صورةٍ أو بايتاتها): صورةٌ والنصّ تحتها. ومع album (صورتان إلى عشر، روابط أو بايتات):
    ألبومٌ والنصّ تحته (والألبوم لا يقبل أزرارًا). فإن رفض تيلغرام الصور أُرسل fallback نصًّا،
    أو النصّ نفسه بمعاينة رابطه إن لم يكن."""
    data = {'chat_id': chat, 'parse_mode': 'HTML'}
    if thread:
        data['message_thread_id'] = thread
    if markup:
        data['reply_markup'] = markup
    if silent:
        data['disable_notification'] = True
    pics = album or ([photo] if photo else [])
    if pics:
        files, refs = {}, []
        for n, p in enumerate(pics):
            if isinstance(p, bytes):
                files[f'p{n}'] = (f'p{n}.jpg', p)
                refs.append(f'attach://p{n}')
            else:
                refs.append(p)
        if len(pics) == 1:
            one = {'photo': ('p0.jpg', pics[0])} if isinstance(pics[0], bytes) else None
            j = tg('sendPhoto', files=one, caption=text, **data, **({} if one else {'photo': refs[0]}))
        else:
            media = [{'type': 'photo', 'media': r} for r in refs]
            media[0].update(caption=text, parse_mode='HTML')
            j = tg('sendMediaGroup', files=files or None, media=media,
                   **{k: v for k, v in data.items() if k not in ('reply_markup', 'parse_mode')})
            if j.get('ok'):
                j['result'] = j['result'][0]
        if j.get('ok'):
            time.sleep(1.1 * len(pics))
            return j
        why = j.get('description', '')
        if j.get('error_code') == 403 or THREAD_GONE.search(why) or GROUP_GONE.search(why):
            return j        # العلّة في الوجهة لا في الصورة: يعالجها المرسِل
        print('    الصور رُفضت، فيُرسل النصّ وحده:', why)
        if fallback is None:
            preview = True
        else:
            text = fallback
    j = tg('sendMessage', text=text[:4096], link_preview_options={'is_disabled': not preview}, **data)
    if j.get('ok'):
        time.sleep(1.1)
    return j


def tg_send(text, preview=False, markup=None, silent=False, photo=None, album=None, fallback=None):
    """رسالةٌ إلى محادثتك الخاصّة مع البوت."""
    j = tg_post(os.environ['TELEGRAM_CHAT_ID'], text, preview, markup, silent,
                photo=photo, album=album, fallback=fallback)
    if not j.get('ok'):
        print('send failed:', j)
        return False
    return j['result']['message_id']


THREAD_GONE = re.compile(r'thread not found|TOPIC_DELETED|TOPIC_CLOSED|TOPIC_ID_INVALID', re.I)
GROUP_GONE = re.compile(r'chat not found|not enough rights|not a forum|have no rights|CHAT_ADMIN_REQUIRED|'
                        r'administrator rights|CHAT_WRITE_FORBIDDEN|bot is not a member|group chat was upgraded', re.I)


def topic_key(src):
    """مفتاح موضوع المصدر في المجموعة: «topic» إن ضُمّ إلى موضوع مصدرٍ آخر، وإلّا معرّفه."""
    return src.get('topic') or src['id']


def topic_title(src):
    """اسم موضوع المصدر: «topic_name» إن كان (لموضوعٍ يجمع مصدرين)، وإلّا رمزه واسمه."""
    return src.get('topic_name') or f"{src.get('icon', '🔔')} {src['name']}"


class Group:
    """مجموعة المواضيع (السرّ TELEGRAM_GROUP_ID): موضوعٌ لكلّ موقع يصنعه البوت، و«حال المواقع» والتنبيهات في General.
    فإن لم تُضبط، أو رفضت الإرسال، وصل كلّ شيءٍ إلى المحادثة الخاصّة كما كان، مع تنبيهٍ واحد."""

    def __init__(self, state, create=True):
        self.id = os.environ.get('TELEGRAM_GROUP_ID', '').strip()
        self.create = create     # send-recent لا يحفظ state.json، فلا يصنع مواضيع: ما لا موضوع له يذهب إلى General
        self.skip = False        # رفضت المجموعة في هذا الفحص، فلا تُجرَّب ثانيةً حتّى الفحص القادم
        g = state.get('group') or {}
        if g.get('id') != self.id:   # مجموعةٌ أخرى: مواضيعها غير مواضيع القديمة
            g = {'id': self.id, 'topics': {}, 'unpin': []}
        if create:
            state['group'] = g
        self.g = g
        self.titles = {}         # مفتاح الموضوع ← اسمه، من الإعداد (ensure_topics)

    @property
    def on(self):
        return bool(self.id) and not self.skip

    def refused(self, j):
        """هل الخطأ من المجموعة نفسها (طُرد البوت، أو لا صلاحيّة، أو ليست منتدى)؟ فيُنبَّه مرّةً ويُرجع إلى الخاصّ."""
        why = j.get('description', '')
        if j.get('error_code') != 403 and not GROUP_GONE.search(why):
            return False
        print('المجموعة رفضت:', why)
        self.skip = True
        if not self.g.get('down'):
            self.g['down'] = True
            tg_send(f'⚠️ مجموعة المواضيع رفضت الإرسال ({html.escape(why[:150])})، '
                    'فصار الجديد يصلك هنا حتّى تُصلَح. أعد البوت مشرفًا فيها بصلاحيّة إدارة المواضيع.')
        return True

    def worked(self):
        if self.g.pop('down', None):
            tg_send('✅ عادت مجموعة المواضيع تعمل، فصار الجديد يصل إليها.')

    def topic(self, src):
        """رقم موضوع الموقع (يُصنع إن لم يكن)، أو None لـ General، أو False إن رفضت المجموعة."""
        sid = topic_key(src)
        if sid in self.g['topics'] or not self.create:
            return self.g['topics'].get(sid)
        name = self.titles.get(sid) or topic_title(src)
        j = tg('createForumTopic', chat_id=self.id, name=name[:128])
        if not j.get('ok'):
            if self.refused(j):
                return False
            print(f'تعذّر صنع موضوع {sid}:', j.get('description'))
            return None
        self.g['topics'][sid] = j['result']['message_thread_id']
        self.g.setdefault('names', {})[sid] = name
        self.g['unpin'].append(sid)       # تيلغرام يثبّت أوّل رسالةٍ في الموضوع الجديد، فيُلغى تثبيتها بعدها
        return self.g['topics'][sid]

    def drop(self, key):
        """يحذف موضوعًا لم يعد مصدرٌ يرسل إليه (أُزيل مصدره أو ضُمّ إلى موضوعٍ آخر)، برسائله."""
        tid = self.g['topics'][key]
        j = tg('deleteForumTopic', chat_id=self.id, message_thread_id=tid)
        if j.get('ok') or THREAD_GONE.search(j.get('description', '')):
            print(f'حُذف موضوع {key} ({tid})')
            self.g['topics'].pop(key)
            self.g.get('names', {}).pop(key, None)
            if key in self.g['unpin']:
                self.g['unpin'].remove(key)
        elif not self.refused(j):
            print(f'تعذّر حذف موضوع {key}:', j.get('description'))

    def ensure_topics(self, cfg):
        """يرتّب المواضيع على الإعداد: يحذف ما لا يرسل إليه مصدر، ويعيد تسمية ما تغيّر اسمه،
        ويصنع موضوع كلّ موقعٍ مفعّل بترتيب الإعداد فتظهر كلّها من أوّل فحص."""
        srcs = [s for src in cfg['sources'] for s in (src, shorts_of(src)) if s]
        for s in srcs:      # اسم الموضوع من المصدر الذي يحمل مفتاحه، وإلّا من أوّل مصدرٍ يرسل إليه
            if topic_key(s) == s['id'] or topic_key(s) not in self.titles:
                self.titles[topic_key(s)] = topic_title(s)
        keep = {topic_key(s) for s in srcs}     # والمصادر الموقوفة تبقى مواضيعها، فإن أُعيدت عادت إليها
        keep |= set(cfg.get('keep_topics', []))     # ومواضيع يكتب فيها بوتٌ آخر (فاحص الحاسوب) لا تُحذف
        for key in [k for k in self.g['topics'] if k not in keep]:
            if self.on:
                self.drop(key)
        names = self.g.setdefault('names', {})
        for key, tid in list(self.g['topics'].items()):
            want = self.titles.get(key)
            if want and names.get(key) != want and self.on:
                j = tg('editForumTopic', chat_id=self.id, message_thread_id=tid, name=want[:128])
                if j.get('ok') or 'NOT_MODIFIED' in j.get('description', ''):
                    names[key] = want
                elif THREAD_GONE.search(j.get('description', '')):
                    print(f'موضوع {key} ({tid}) لم يعد في المجموعة، فيُنسى (ويُصنع إن أُرسل إليه)')
                    self.g['topics'].pop(key)
                elif not self.refused(j):
                    print(f'تعذّرت تسمية موضوع {key}:', j.get('description'))
        for src in cfg['sources']:
            if src.get('enabled', True):
                for s in (src, shorts_of(src)):
                    if s and self.on:
                        self.topic(s)

    def send(self, src, text, preview=False, markup=None, silent=False, photo=None, album=None, fallback=None):
        """جديد الموقع إلى موضوعه؛ ويعيد رقم الرسالة أو False كما تفعل tg_send."""
        for attempt in (1, 2):
            if not self.on:
                break
            tid = self.topic(src)
            if tid is False:
                break
            j = tg_post(self.id, text, preview, markup, silent, thread=tid, photo=photo, album=album, fallback=fallback)
            if j.get('ok'):
                self.worked()
                if tid and topic_key(src) in self.g['unpin']:
                    tg('unpinAllForumTopicMessages', chat_id=self.id, message_thread_id=tid)
                    self.g['unpin'].remove(topic_key(src))
                return j['result']['message_id']
            if attempt == 1 and tid and THREAD_GONE.search(j.get('description', '')):
                print(f'موضوع {topic_key(src)} حُذف، فيُصنع من جديد')
                self.g['topics'].pop(topic_key(src), None)
                continue
            if self.refused(j):
                break
            print('send failed:', j)
            return False
        return tg_send(text, preview, markup, silent, photo, album, fallback)

    def general(self, text, silent=False):
        """رسالةٌ إلى General في المجموعة، أو إلى الخاصّ إن لم تكن."""
        if self.on:
            j = tg_post(self.id, text, silent=silent)
            if j.get('ok'):
                self.worked()
                return j['result']['message_id']
            if not self.refused(j):
                print('send failed:', j)
                return False
        return tg_send(text, silent=silent)

    def alert(self, text):
        """تنبيهٌ إلى الخاصّ وإلى General معًا."""
        ok = tg_send(text)
        if self.on:
            self.refused(tg_post(self.id, text))
        return ok


def a(url, text):
    return f'<a href="{html.escape(url, True)}">{html.escape(text, False)}</a>'


EP_PATTERNS = [
    re.compile(r'^(?P<s>.+?)[\s\-—:|]*(?:الحلقة|حلقة)\s*(?P<e>\d+)'),
    re.compile(r'^(?P<s>.+?)\s+(?:Season\s+(?P<season>\d+)\s+)?Episode\s+(?P<e>\d+)', re.I),
    re.compile(r'^(?P<s>.+?)\s+S(?P<season>\d+)E(?P<e>\d+)', re.I),
]
PREFIX = re.compile(r'^(?:مشاهدة\s+)?(?:(?:انمي|أنمي|مسلسل|برنامج)\s+)?')
FINAL = re.compile(r'ال[اأ]خيرة')


def tidy(title):
    """العنوان بلا «مسلسل/انمي» في أوّله ولا «مترجم اون لاين» في آخره."""
    t = PREFIX.sub('', title)
    t = re.sub(r'\s+(?:مترجم[ةه]?)?(?:\s*(?:اون|أون)\s+لاين)?\s*$', '', t)
    return t.strip() or title


def split_episode(title):
    """(المسلسل، رقم الحلقة، تتمّة العنوان بعد «:» إن كانت) من عنوان حلقة، أو (None, None, '')."""
    for pat in EP_PATTERNS:
        m = pat.search(title)
        if m:
            name = PREFIX.sub('', m.group('s')).strip(' -—:|')
            if m.groupdict().get('season'):
                name += f" الموسم {int(m.group('season'))}"
            if 'مدبلج' in title:
                name += ' (مدبلج)'
            rest = title[m.end():].strip()
            return name, int(m.group('e')), rest if rest.startswith(':') else ''
    return None, None, ''


def ranges(nums):
    nums, out = sorted(set(nums)), []
    for n in nums:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return '، '.join(f'{x}' if x == y else f'{x}–{y}' for x, y in out)


def site_lines(items):
    """أسطر رسالة الموقع: حلقات المسلسل الواحد في سطرٍ واحد، برابط أحدثها."""
    return ['• ' + body for _, body in site_entries(items)]


def site_entries(items):
    """(أحدث عنصرٍ في السطر، نصّ السطر بلا علامته) لكلّ سطرٍ من أسطر رسالة الموقع."""
    groups, order = {}, []
    for it in items:
        name, ep, rest = split_episode(it['title'])
        k = name or ('\0' + it['key'])
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append((ep, rest, it))
    lines = []
    for k in order:
        g = groups[k]
        ep, rest, last = max(g, key=lambda x: x[0] or 0)
        final = ' (الأخيرة)' if FINAL.search(last['title']) else ''
        if ep is None:
            lines.append((last, a(last['url'], tidy(last['title'])[:200])))
        elif len(g) == 1:
            lines.append((last, f"{a(last['url'], k)} — الحلقة {ep}{html.escape(rest, False)}{final}"))
        else:
            lines.append((last, f"{a(last['url'], k)} — الحلقات {ranges(e for e, _, _ in g)}{final}"))
    return lines


def times_ar(n):
    return 'مرّة' if n == 1 else 'مرّتين' if n == 2 else f'{n} مرّات' if n <= 10 else f'{n} مرّة'


def count_ar(n):
    return 'جديدٌ واحد' if n == 1 else ('جديدان' if n == 2 else f'{n} جديدة' if n <= 10 else f'{n} جديدًا')


def fmt_site(src, items, limit=3500):
    """جديد الموقع في رسالةٍ واحدة (أو أكثر إن طال)، والأقدم أوّلًا."""
    head = f"{src.get('icon', '🔔')} <b>{html.escape(src['name'])}</b> · {count_ar(len(items))}"
    msgs, cur = [], head
    for line in site_lines(items):
        if len(cur) + len(line) + 1 > limit:
            msgs.append(cur)
            cur = f"{src.get('icon', '🔔')} <b>{html.escape(src['name'])}</b> (تابع)"
        cur += '\n' + line
    msgs.append(cur)
    return msgs


# ------------------------------------------------------------------ صور الإصدارات (قرار المستخدم 2026-12-02)
# جديد المواقع يصل ألبومًا: حتّى عشر صور، وتحتها القائمة نفسها، وكلّ سطرٍ له صورةٌ مرقّمٌ برقم صورته.
KEYCAPS = ['1️⃣', '2️⃣', '3️⃣', '4️⃣', '5️⃣', '6️⃣', '7️⃣', '8️⃣', '9️⃣', '🔟']
ALBUM_MAX = 10
BAD_IMG = re.compile(r'favicon|logo|(?:^|[-_.])icon|avatar|placeholder', re.I)


def page_image(html_text):
    """صورة الصفحة: og:image أو twitter:image أو صورة بياناتها المنظّمة (ld+json)، ما لم تكن شعار الموقع."""
    cands = []
    for prop in ('og:image', 'twitter:image'):
        cands += re.findall(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]*content=["\']([^"\']+)', html_text)
        cands += re.findall(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']{prop}["\']', html_text)
    cands += re.findall(r'"image"\s*:\s*"([^"]+)"', html_text)
    cands += re.findall(r'"image"\s*:\s*\{[^}]*"url"\s*:\s*"([^"]+)"', html_text)
    for c in cands:
        c = html.unescape(c).replace('\\/', '/').strip()
        if c.startswith('//'):
            c = 'https:' + c
        if c.startswith('http') and not BAD_IMG.search(c.rsplit('/', 1)[-1]):
            return c
    return None


def item_image(src, it):
    """رابط صورة العنصر: من قارئه إن أعطاها (img)، وإلّا من صفحته؛ وفي WCO من صفحة المسلسل
    (حلقاته الجديدة بلا صورة). أو None."""
    if it.get('img'):
        return it['img']
    url = it.get('url')
    if not url:
        return None
    h = get(url, timeout=20).text
    if src.get('image') == 'wco_series':
        m = re.search(r'href="(/anime/[^"?]+)', h)
        if not m:
            return None
        s = get(re.sub(r'^(https?://[^/]+).*', r'\1', url) + m.group(1), timeout=20).text
        m = re.search(r'<img[^>]+class="img5"[^>]+src="([^"]+)"', s)
        return ('https:' + m.group(1) if m.group(1).startswith('//') else m.group(1)) if m else None
    img = page_image(h)
    if img:     # carateen: الصورة الأصليّة لا نسختها المصغّرة بصيغة webp
        m = re.search(r'/THUMBOR_GENERATED/.*?/(https?://.+)$', img)
        img = m.group(1) if m else img
    return img


def image_bytes(url, referer):
    """الصورة نفسها (JPEG أو PNG، دون 10 م.ب) تُنزَّل هنا ثمّ تُرفع، فلا يتعثّر بها خادم تيلغرام. أو None."""
    for ref in (None, referer):     # بلا Referer أوّلًا (مخزن carateen يرفضه)، ثمّ به (مواقع تمنع الربط من خارجها)
        try:
            r = requests.get(url, headers={**UA, **({'Referer': ref} if ref else {})}, timeout=20)
            b = r.content
            if r.status_code == 200 and 2000 < len(b) < 10_000_000 and (b[:3] == b'\xff\xd8\xff' or b[:8] == b'\x89PNG\r\n\x1a\n'):
                return b
        except requests.RequestException:
            pass
        if not referer:
            break
    return None


def entry_photo(src, it):
    try:
        url = item_image(src, it)
        return image_bytes(url, it.get('url')) if url else None
    except Exception as e:
        print(f"    صورة «{it.get('title', '')[:40]}»: {type(e).__name__}")
        return None


def site_albums(src, items):
    """جديد الموقع رسائلَ: (نصّ تحت الصور، صورها، النصّ نفسه بلا صور). حتّى عشر صورٍ في الرسالة،
    ونصّها في حدود ما يقبله تيلغرام تحت الصور (1024)، أو 3500 إن لم تكن فيها صورة."""
    entries = site_entries(items)
    with ThreadPoolExecutor(6) as ex:
        photos = list(ex.map(lambda e: entry_photo(src, e[0]), entries))
    got = sum(1 for p in photos if p)
    if got < len(entries):
        print(f"    {src['id']}: صور {got} من {len(entries)}")
    icon, name = src.get('icon', '🔔'), html.escape(src['name'])
    first = f"{icon} <b>{name}</b> · {count_ar(len(items))}"

    def build(head, chunk):
        pics = [p for _, p in chunk if p]
        numbered = len(pics) > 1
        lines, n = [head], 0
        for body, p in chunk:
            if p and numbered:
                lines.append(f'{KEYCAPS[n]} {body}')
                n += 1
            else:
                lines.append('• ' + body)
        plain = '\n'.join([head] + ['• ' + b for b, _ in chunk])
        return '\n'.join(lines), pics, plain

    def fits(head, chunk):
        if sum(1 for _, p in chunk if p) > ALBUM_MAX:
            return False
        text, pics, _ = build(head, chunk)
        return u16(html.unescape(re.sub(r'<[^>]+>', '', text))) <= (CAPTION_MAX if pics else 3500)

    out, head, cur = [], first, []
    for (it, body), p in zip(entries, photos):
        if cur and not fits(head, cur + [(body, p)]):
            out.append(build(head, cur))
            head, cur = f"{icon} <b>{name}</b> (تابع)", []
        cur.append((body, p))
    if cur:
        out.append(build(head, cur))
    return out


def iso_secs(d):
    m = re.fullmatch(r'P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', d or '')
    if not m:
        return None
    dd, h, mi, se = (int(x or 0) for x in m.groups())
    return ((dd * 24 + h) * 60 + mi) * 60 + se


def clock(secs):
    h, r = divmod(secs, 3600)
    return f'{h}:{r // 60:02d}:{r % 60:02d}' if h else f'{r // 60}:{r % 60:02d}'


def yt_details(items):
    """مدّة كلّ فيديو، وهل هو بثٌّ أو عرضٌ قادم أو Short: {المعرّف: {...}}. وحدةٌ لكلّ 50 فيديو."""
    key = os.environ.get('YT_API_KEY', '').strip()
    ids = [it['key'][9:] for it in items if it['key'].startswith('yt:video:')]
    out = {}
    if not key or not ids:
        return out
    try:
        for i in range(0, len(ids), 50):
            j = yt_get('videos', key, part='contentDetails,snippet,liveStreamingDetails', id=','.join(ids[i:i + 50]))
            for v in j.get('items', []):
                secs = iso_secs(v.get('contentDetails', {}).get('duration'))
                live = v.get('snippet', {}).get('liveBroadcastContent', 'none')
                start = (v.get('liveStreamingDetails') or {}).get('scheduledStartTime')
                short = False
                if secs and secs <= 180 and live == 'none':   # Short: رابط /shorts/ يُفتح ولا يُحوَّل
                    try:
                        r = requests.head(f"https://www.youtube.com/shorts/{v['id']}", headers=UA, timeout=15,
                                          allow_redirects=False)
                        short = r.status_code == 200
                    except requests.RequestException:
                        pass
                th = v.get('snippet', {}).get('thumbnails', {})
                thumb = next((th[q]['url'] for q in ('maxres', 'standard', 'high', 'medium', 'default') if q in th), None)
                out[v['id']] = {'secs': secs, 'live': live, 'start': start, 'short': short,
                                'thumb': thumb, 'desc': v.get('snippet', {}).get('description', '')}
    except Exception as e:
        print('    تفاصيل الفيديوهات:', e)
    return out


def fmt_video(src, it, d):
    """رسالة فيديو يوتيوب: القناة ونوع الفيديو، ثمّ العنوان، ثمّ مدّته أو موعده."""
    d = d or {}
    tag = {'live': ' · 🔴 بثٌّ مباشر', 'upcoming': ' · 📅 عرضٌ قادم'}.get(d.get('live'), ' · Short' if d.get('short') else '')
    lines = [f"{src.get('icon', '📺')} <b>{html.escape(it.get('author') or src['name'])}</b>{tag}",
             a(it['url'], it.get('vtitle') or it['title'])]
    if d.get('live') == 'upcoming' and d.get('start'):
        st = datetime.fromisoformat(d['start'].replace('Z', '+00:00')).astimezone()
        lines.append(f'🕒 يبدأ {day_time(st)}')
    elif d.get('secs'):
        lines.append(f"⏱ {clock(d['secs'])}")
    text = '\n'.join(lines)
    # نبذة الفيديو في اقتباسٍ مطويّ (تُفتح بالضغط)، على قدر ما يبقى من 1024 حرفًا تحت الصورة (قرار المستخدم 2026-12-02)
    desc = re.sub(r'\n{3,}', '\n\n', (d.get('desc') or '').strip())
    room = CAPTION_MAX - u16(html.unescape(re.sub(r'<[^>]+>', '', text))) - 1
    if desc and room > 40:
        if u16(desc) > room:
            while u16(desc) > room - 1:
                desc = desc[:-max(1, (u16(desc) - room) // 2)]
            desc = desc.rstrip() + '…'
        text += '\n<blockquote expandable>' + html.escape(desc, False) + '</blockquote>'
    return text


CAPTION_MAX = 1024      # أقصى نصٍّ تحت صورةٍ في تيلغرام، بوحدات UTF-16 (الرمز التعبيريّ بوحدتين)


def u16(s):
    return len(s.encode('utf-16-le')) // 2


DAYS = ['الإثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']


def day_time(t):
    """«14:05» إن كان اليوم، و«أمس 14:05»، وإلّا «الخميس 14:05» في الأسبوع، أو التاريخ."""
    now = datetime.now(t.tzinfo)
    days = (now.date() - t.date()).days
    hm = t.strftime('%H:%M')
    if days == 0:
        return hm
    if days == 1:
        return f'أمس {hm}'
    if days == -1:
        return f'غدًا {hm}'
    if -6 <= days < 7:
        return f'{DAYS[t.weekday()]} {hm}'
    return t.strftime('%Y-%m-%d ') + hm


def shorts_of(src):
    """موضوع Shorts يوتيوب (إعداد «shorts» في مصدر يوتيوب): وجهة إرسالٍ فقط، ومفاتيحه وحاله في مصدر يوتيوب نفسه."""
    s = src.get('shorts') if src.get('type') == 'youtube' else None
    if not isinstance(s, dict):     # ولا موضوع لها إن لم تُضبط، أو كانت "skip" (لا تُرسل أصلًا)
        return None
    return {'id': s.get('id', src['id'] + '-shorts'), 'icon': s.get('icon', '📱'),
            'name': s.get('name', src['name'] + ' · Shorts'), 'type': 'youtube'}


def send_new(cfg, src, items, out=None):
    """يرسل جديد مصدرٍ (الأقدم أوّلًا) بـ out(وجهة، نصّ): فيديوهات يوتيوب كلٌّ في رسالة بأزرارها،
    والـShorts في موضوعها إن كان لها موضوع، ولا تُرسل إن كان إعدادها "skip"؛ وغيرها رسالةٌ للموقع."""
    out = out or (lambda to, t, **k: tg_send(t, **k))
    ok = True
    if src['type'] != 'youtube':
        one = len(items) == 1 and src.get('preview', False)
        for text, pics, plain in site_albums(src, items):
            if len(pics) > 1:
                ok = bool(out(src, text, album=pics, fallback=plain)) and ok
            elif pics:
                ok = bool(out(src, text, photo=pics[0], fallback=plain)) and ok
            else:
                ok = bool(out(src, text, preview=one)) and ok
        return ok
    det = yt_details(items)
    shorts = shorts_of(src)
    parts = {}          # الوجهة ← فيديوهاتها، بترتيبها
    skipped = 0
    for it in items:
        short = (det.get(it['key'][9:]) or {}).get('short')
        if short and src.get('shorts') == 'skip':
            skipped += 1        # تُسجَّل مع ما فُحص فلا تعود، ولا تُرسل
            continue
        to = shorts if shorts and short else src
        parts.setdefault(to['id'], (to, []))[1].append(it)
    if skipped:
        print(f'    Shorts متروكة: {skipped}')
    for to, part in parts.values():
        print(f"    {to['id']}: {len(part)}")
        if len(part) <= src.get('max_single', MAX_SINGLE):
            for it in part:     # صورة الفيديو يرسلها البوت بنفسه: معاينة تيلغرام لرابط يوتيوب تغيب أحيانًا (2026-12-02)
                d = det.get(it['key'][9:]) or {}
                ok = bool(out(to, fmt_video(src, it, d), preview=True, photo=d.get('thumb'),
                              markup=yt_buttons(cfg, it))) and ok
        else:
            for m in fmt_site(to, part):
                ok = bool(out(to, m)) and ok
    return ok


def update_status(cfg, state, results, grp):
    """رسالة «حال المواقع» المثبّتة: تُعدَّل بصمت بعد كلّ فحص، وتُرسل وتُثبَّت إن لم تكن."""
    lines = [f'📌 <b>حال المواقع</b>', f'آخر فحص: {day_time(datetime.now().astimezone())}', '']
    for src in cfg['sources']:
        if not src.get('enabled', True):
            continue
        sid, r = src['id'], results.get(src['id'])
        name = f"{src.get('icon', '🔔')} {html.escape(src['name'])}"
        last = state.get('last_new', {}).get(sid)
        since = f' · آخر جديد {day_time(datetime.fromisoformat(last))}' if last else ''
        if r is None:
            continue
        if r[0] == 'new':
            lines.append(f'{name} — <b>{count_ar(r[1])}</b>')
        elif r[0] == 'none':
            lines.append(f'{name} — لا جديد{since}')
        elif r[0] == 'seed':
            lines.append(f'{name} — أوّل فحص: سُجّل ما فيه')
        else:
            lines.append(f'⚠️ {html.escape(src["name"])} — تعذّر فحصه آخر {times_ar(r[1])}{since}')
    text = '\n'.join(lines)
    # في General من المجموعة إن كانت، وإلّا في الخاصّ؛ وإن انتقلت حُذفت القديمة
    private = os.environ['TELEGRAM_CHAT_ID']
    chat = grp.id if grp.on else private
    mid, old = state.get('status_msg'), str(state.get('status_chat') or private)
    if mid and old == str(chat):
        j = tg('editMessageText', chat_id=chat, message_id=mid, text=text, parse_mode='HTML',
               link_preview_options={'is_disabled': True})
        if j.get('ok') or 'not modified' in j.get('description', ''):
            return
        print('رسالة الحال: تعذّر تعديلها، فتُرسل من جديد:', j.get('description'))
    elif mid and not grp.skip:      # انتقلت إلى المجموعة أو منها (لا لرفضٍ عابر في هذا الفحص): تُحذف القديمة
        if not tg('deleteMessage', chat_id=old, message_id=mid).get('ok'):
            tg('unpinChatMessage', chat_id=old, message_id=mid)
    j = tg_post(chat, text, silent=True)
    if not j.get('ok') and chat != private and grp.refused(j):
        chat = private
        j = tg_post(chat, text, silent=True)
    if j.get('ok'):
        mid = j['result']['message_id']
        state['status_msg'], state['status_chat'] = mid, str(chat)
        tg('pinChatMessage', chat_id=chat, message_id=mid, disable_notification=True)


# ------------------------------------------------------------------ التشغيل

def load_json(p, default):
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def same(key):
    """مفتاح العنصر بلا اسم الموقع: المواقع تغيّر عناوينها (topcinemaa.com ← .vip)، فلا يُعدّ قديمها جديدًا."""
    return re.sub(r'^https?://[^/]+', '', key)


def run(args):
    cfg = load_json(CFG_PATH, None)
    state = load_json(STATE_PATH, {})
    state.setdefault('seen', {})
    state.setdefault('fail', {})
    state.setdefault('groups', {})
    state.setdefault('last_new', {})
    state.setdefault('off', [])
    state.setdefault('checked', {})
    send = not (args.dry or args.probe)
    quiet_log = bool(os.environ.get('GITHUB_ACTIONS'))      # سجلّ GitHub عامّ: لا تُطبع فيه عناوين المصادر الخاصّة
    grp = Group(state)
    if send:
        grp.ensure_topics(cfg)
    total = 0
    results = {}
    for src in cfg['sources']:
        sid = src['id']
        if not src.get('enabled', True) and not args.probe:
            if send and sid not in state['off']:
                state['off'].append(sid)     # فإن أُعيد يُسجَّل ما فيه بلا إرسال، فلا يصل قديمه
            continue
        seen_list = state['seen'].get(sid, [])
        seen = {same(k) for k in seen_list}
        every, last = src.get('every_hours'), state['checked'].get(sid)
        if every and last and not args.probe and seen_list and                 datetime.now().astimezone() - datetime.fromisoformat(last) < timedelta(hours=every, minutes=-10):
            results[sid] = ('none', 0)      # لا يُفحص في كلّ نبضة (every_hours)
            continue
        t0 = time.time()
        try:
            items = READERS[src['type']]({**src, '_known': seen})
        except Exception as e:
            n = state['fail'].get(sid, 0) + 1
            print(f'✗ {sid}: {type(e).__name__}: {str(e) if args.probe else str(e)[:200]}')
            results[sid] = ('fail', n)
            if send:
                state['fail'][sid] = n
                if n == src.get('fail_alert', FAIL_ALERT):
                    grp.alert(f"⚠️ لم أستطع فحص «{html.escape(src['name'])}» في آخر {n} محاولات "
                            f"({html.escape(type(e).__name__)}). سأستمرّ في المحاولة.")
            continue
        if items is None:
            print(f'– {sid}: لا إعداد بعد، تُخطّي')
            continue
        if send and state['fail'].get(sid, 0) >= src.get('fail_alert', FAIL_ALERT):
            grp.alert(f"✅ عاد فحص «{html.escape(src['name'])}» يعمل.")
        state['fail'].pop(sid, None)

        # العنصر الواحد بعنوانين للموقع (أثناء انتقاله) عنصرٌ واحد
        uniq = set()
        items = [it for it in items if not (same(it['key']) in uniq or uniq.add(same(it['key'])))]
        groups = set(state['groups'].get(sid, []))
        fresh = [it for it in items if same(it['key']) not in seen]
        if 'group' in (items[0] if items else {}):
            # مجموعةٌ جديدة (قناة أو مستودع أُضيف): تُسجَّل عناصرها بلا إرسال
            fresh = [it for it in fresh if it['group'] in groups]
            groups |= {it['group'] for it in items}
        fresh = [it for it in fresh if not it.get('quiet')]     # يُسجَّل ولا يُرسل (إصدارٌ تجريبيّ)
        revived = sid in state['off'] and src.get('enabled', True)    # مصدرٌ أُعيد بعد إيقافه: ما فاته قديم
        # مصدرٌ صار يُعرف عنصره بعنوانه (key: title) وسجلّه كلّه روابط: كلّ ما في الصفحة «جديد» بمفتاحه الجديد
        rekeyed = src.get('key') == 'title' and bool(seen_list) and not any(k.startswith('t:') for k in seen_list)
        seed = not seen_list or revived or rekeyed
        if seed:
            fresh = []          # أوّل فحصٍ للمصدر، أو أوّل فحصٍ بعد إعادته أو بعد تبديل مفتاحه: تسجيلٌ بلا إرسال
        dt = time.time() - t0
        print(f'✓ {sid}: {len(items)} عنصرًا، الجديد {len(fresh)}'
              + (' (أُعيد بعد إيقافه: تسجيل فقط)' if revived else ' (تبدّل مفتاحه إلى العنوان: تسجيل فقط)' if rekeyed
                 else ' (أوّل فحص: تسجيل فقط)' if seed else '')
              + f' [{dt:.1f}s]')
        if (args.probe or args.dry) and not (src.get('private') and quiet_log):
            for it in (items if args.probe else fresh)[:3 if args.probe else 50]:
                print('    ', it['title'][:110], '|', it['url'][:90])
        results[sid] = ('seed', 0) if seed else ('new', len(fresh)) if fresh else ('none', 0)
        if not send:
            continue
        fresh.reverse()  # الأقدم أوّلًا
        ok = send_new(cfg, src, fresh, grp.send) if fresh else True
        if fresh and ok:
            state['last_new'][sid] = datetime.now().astimezone().isoformat(timespec='seconds')
        if not ok:
            print(f'  لم يُرسل كلّ جديد {sid}، فلن يُسجَّل حتّى يُرسل في الفحص القادم')
            continue
        total += len(fresh)
        keys = [it['key'] for it in items] + [k for k in seen_list if same(k) not in uniq]
        state['seen'][sid] = keys[:max(src.get('keep', KEEP_KEYS), len(items))]
        state['checked'][sid] = datetime.now().astimezone().isoformat(timespec='seconds')
        if groups:
            state['groups'][sid] = sorted(groups)
        if revived:
            state['off'].remove(sid)
    if send:
        state['last_run'] = datetime.now().isoformat(timespec='seconds')
        update_status(cfg, state, results, grp)
        tmp = STATE_PATH.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf-8')
        tmp.replace(STATE_PATH)
        print(f'أُرسل {total} عنصرًا.')


def hours_ar(h):
    h = int(h) if float(h).is_integer() else h
    if h == 1:
        return 'ساعة'
    if h == 2:
        return 'ساعتين'
    return f'{h} ساعات' if isinstance(h, int) and 3 <= h <= 10 else f'{h} ساعة'


def send_recent(hours, dry=False):
    """يرسل ما نُشر في آخر «hours» ساعة من كلّ مصدرٍ له تاريخ نشر، ولا يمسّ state.json.
    والمصدر الذي لا تاريخ فيه يُذكر في آخر رسالة."""
    cfg = load_json(CFG_PATH, None)
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec='seconds')
    grp = Group(load_json(STATE_PATH, {}), create=False)     # مواضيع المواقع من state.json، وGeneral للعناوين
    show = (lambda t, preview=False, markup=None, silent=False, photo=None, album=None, fallback=None:
            print('---\n' + (f'[صورة: {photo if isinstance(photo, str) else "مرفوعة"}]\n' if photo else '')
                  + (f'[ألبوم: {len(album)} صور]\n' if album else '') + t
                  + (f'\n[أزرار: {len(markup["inline_keyboard"])} صفّ]' if markup else '')) or True)
    out = show if dry else grp.general
    out(f'🕒 ما نُشر في آخر {hours_ar(hours)}')
    undated, total = [], 0
    for src in cfg['sources']:
        if not src.get('enabled', True) or src.get('every_hours'):     # «My Works» لا تاريخ نشرٍ فيها
            continue
        try:
            items = READERS[src['type']](src)
        except Exception as e:
            print(f"✗ {src['id']}: {type(e).__name__}: {str(e)[:200]}")
            out(f"⚠️ «{html.escape(src['name'])}»: تعذّر فحصه الآن.")
            continue
        if items is None:
            continue
        if not any(it.get('date') for it in items):
            undated.append(src['name'])
            continue
        recent = sorted((it for it in items if it.get('date', '') >= cutoff and not it.get('quiet')),
                        key=lambda it: it['date'])
        print(f"✓ {src['id']}: {len(recent)} في آخر {hours_ar(hours)}")
        total += len(recent)
        if recent:
            send_new(cfg, src, recent, (lambda to, t, **k: show(t, **k)) if dry else grp.send)
    note = f'انتهى: {total} عنصرًا.'
    if undated:
        note += ('\nهذه المواقع لا تذكر وقت النشر، فلا يُعرف منها ما نُشر في ساعاتٍ بعينها، '
                 'ويصلك جديدها في الفحص المعتاد كلّ ساعة: ' + '، '.join(undated))
    out(note)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--probe', action='store_true')
    ap.add_argument('--test', action='store_true')
    ap.add_argument('--recent', type=float, metavar='HOURS',
                    help='أرسل ما نُشر في آخر عددٍ من الساعات (مع --dry: اطبعه فقط)')
    args = ap.parse_args()
    if args.test:
        ok = bool(tg_send('✅ بوت المواقع يعمل.'))
        grp = Group({}, create=False)
        if grp.id:      # والمجموعة: رسالةٌ في General
            j = tg_post(grp.id, '✅ بوت المواقع يعمل في مجموعة المواضيع.')
            print('المجموعة:', 'تعمل' if j.get('ok') else j.get('description'))
            ok = bool(j.get('ok')) and ok
        sys.exit(0 if ok else 1)
    if args.recent:
        send_recent(args.recent, args.dry)
        return
    run(args)


if __name__ == '__main__':
    main()
