"""Find every category of a chess-results event from one pasted link.

Organisers create the categories of an event as neighbouring tournament pages
(tnr1296690 "... - U08", tnr1296691 "... - U10", ...) that share a title prefix.
We read page titles around the pasted link and keep the ones with the same event name.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import requests

from .pairings import checked_url
from .selection import category_key

WINDOW = 40           # tournament numbers scanned on each side of the pasted one
WORKERS = 6
RETRIES = 2           # a page that fails to load is retried before it counts as unreadable
TIMEOUT = 12
TITLE_PREFIX = re.compile(r'^\s*Chess-Results Server\s+Chess-results\.com\s*-\s*', re.I)


def tournament_number(link):
    parts = checked_url(link)
    match = re.search(r'/tnr(\d+)\.aspx$', parts.path, re.I)
    if match:
        return int(match[1]), parts.hostname
    from urllib.parse import parse_qs
    query = parse_qs(parts.query)
    for key in ('tnr', 'tno'):
        for value in query.get(key, []):
            if value.isdigit():
                return int(value), parts.hostname
    raise ValueError('The link must identify a tournament (tnr123.aspx).')


def split_title(title):
    """'27th Asian Youth ... 2025 - G12' -> ('27th Asian Youth ... 2025', 'G12'); ' | ' and dashes also separate."""
    title = re.sub(r'\s+', ' ', TITLE_PREFIX.sub('', title)).strip()
    separators = list(re.finditer(r'\s[|\u2013\u2014-]\s', title))
    if not separators:
        return title, ''
    last = separators[-1]
    return title[:last.start()], title[last.end():]


def category_from_suffix(suffix):
    """Map a section name to the app's category key (B/G + age). Open/Under sections count as boys."""
    s = suffix.strip().upper()
    m = re.fullmatch(r'([OUW])\s*0*(\d{3,4})', s)      # rating sections: U1700 / O1700 (open), W2000 (women)
    if m:
        return category_key(m[1] + m[2])
    m = re.fullmatch(r'([BG])\s*0*(\d{1,2})', s)
    if m:
        return category_key(m[1] + m[2])
    m = re.fullmatch(r'U(?:NDER)?\s*0*(\d{1,2})\s*(OPEN|BOYS?|GIRLS?)?', s) or \
        re.fullmatch(r'(OPEN|BOYS?|GIRLS?)\s*U(?:NDER)?\s*0*(\d{1,2})', s)
    if m:
        groups = [g for g in m.groups() if g]
        age = next(g for g in groups if g.isdigit())
        word = next((g for g in groups if not g.isdigit()), '')
        return category_key(('G' if word.startswith('GIRL') else 'B') + age)
    return None


def page_title(session, host, number):
    response = session.get(f'https://{host}/tnr{number}.aspx?lan=1', timeout=TIMEOUT)
    response.raise_for_status()
    match = re.search(r'<title>(.*?)</title>', response.text, re.S | re.I)
    return re.sub(r'\s+', ' ', match[1]).strip() if match else ''


def discover_event(link, *, fetch_title=None, notify=lambda text: None, cancelled=lambda: False):
    """Return {'event': name, 'items': [{'tnr','category','section','link'}], 'unreadable': pages that could not be loaded}."""
    seed, host = tournament_number(link)
    own_session = None
    if fetch_title is None:
        own_session = requests.Session()
        own_session.headers['User-Agent'] = 'Mozilla/5.0 (ScoresheetOrganizer)'
        fetch_title = lambda n: page_title(own_session, host, n)  # noqa: E731
    try:
        event, section = split_title(fetch_title(seed))
        if not event:
            raise ValueError('Could not read that chess-results page.')
        found = [(seed, section)]
        numbers = [n for n in range(seed - WINDOW, seed + WINDOW + 1) if n != seed and n > 0]
        done = 0
        unreadable = 0

        def read(n):
            """(number, (event, section), unreadable). Network hiccups are retried, never silently dropped."""
            for attempt in range(RETRIES + 1):
                if cancelled():
                    raise ValueError('Cancelled.')
                try:
                    return n, split_title(fetch_title(n)), False
                except requests.RequestException:
                    if attempt < RETRIES and own_session:
                        time.sleep(0.5 * (attempt + 1))
            return n, ('', ''), True

        # A few pages at a time: fast enough to feel instant, gentle enough for the server.
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for n, (head, tail), failed in pool.map(read, numbers):
                done += 1
                unreadable += failed
                if done % 10 == 0:
                    notify(f'Checked {done} of {len(numbers)} nearby tournaments…')
                if head == event:
                    found.append((n, tail))
        items = [{'tnr': n, 'section': tail, 'category': category_from_suffix(tail),
                  'link': f'https://chess-results.com/tnr{n}.aspx?lan=1'} for n, tail in found]
    finally:
        if own_session:
            own_session.close()
    if not any(i['section'] for i in items):
        items[0]['category'] = None   # a single page with no section name: the user names its category
    items.sort(key=lambda i: (i['category'] is None, i['category'] or '', i['tnr']))
    return {'event': event, 'items': items, 'unreadable': unreadable}


def links_for(categories, items):
    """{category: link} for the wanted categories that the event pages cover."""
    by_category = {i['category']: i['link'] for i in items if i['category']}
    return {c: by_category[category_key(c)] for c in categories if category_key(c) in by_category}
