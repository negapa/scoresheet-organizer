"""Fetch individual round pairings from chess-results, retaining source evidence."""

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from uuid import uuid4

from bs4 import BeautifulSoup
import requests

from .selection import category_key, CHESS_RESULTS_HOSTS


def checked_url(url):
    parts = urlsplit(url.strip())
    if parts.scheme not in {'http', 'https'} or parts.hostname not in CHESS_RESULTS_HOSTS or parts.username or parts.password or parts.port not in {None, 80, 443}:
        raise ValueError('Use a public chess-results.com tournament link.')
    return parts


def round_url(link, number):
    parts = checked_url(link)
    match = re.search(r'/tnr(\d+)\.aspx$', parts.path, re.I)
    query = parse_qs(parts.query)
    tournament = match[1] if match else query.get('tno', query.get('tnr', ['']))[0]
    if not tournament.isdigit() or type(number) is not int or number < 1:
        raise ValueError('The link must identify a tournament (tnr123.aspx or tnrWZ.aspx?tno=123).')
    # Remove player, federation, and other filters so the entire round is read.
    parameters = {'lan':1, 'art':2, 'rd':number, 'SNode':'S0'}
    node=query.get('SNode',['S0'])[0]
    if re.fullmatch(r'S[0-9]+',node):parameters['SNode']=node
    flag=query.get('flag',[''])[0]
    if flag.isdigit():parameters['flag']=flag
    return urlunsplit(('https', parts.hostname, f'/tnr{tournament}.aspx', urlencode(parameters), ''))


ROUND_MARKER = re.compile(r'^Round\s+(\d+)\b', re.I)


def _round_marker(row):
    cells = row.find_all(['th', 'td'], recursive=False)
    match = ROUND_MARKER.match(cells[0].get_text(' ', strip=True)) if len(cells) == 1 else None
    return int(match[1]) if match else None


def _rows_of_round(rows, number):
    """For pages that list every round in one table (each introduced by a 'Round N on <date>' row): the header row
    and game rows of round `number`, or None if that round is not on the page."""
    taken, inside, seen = [], False, False
    for row in rows:
        marker = _round_marker(row)
        if marker is not None:
            seen = True
            inside = marker == number
            continue
        if inside:
            taken.append(row)
    return taken if seen and taken else None


def parse_pairings(html, category, number):
    soup = BeautifulSoup(html, 'html.parser')
    headings = [h.get_text(' ', strip=True) for h in soup.find_all(['h2', 'h3'])]
    heading_text = ' '.join(headings)
    rounds = [int(m) for m in re.findall(r'Pairings/Results\s+Round\s+(\d+)\b', heading_text, re.I)]
    all_rounds_page = False
    if rounds != [number]:
        # Some events ignore the round in the link and show every round on one page, each under its own 'Round N on' row.
        all_rounds_page = not rounds and any(_round_marker(r) is not None for t in soup.find_all('table') for r in t.find_all('tr'))
        if not all_rounds_page:
            raise ValueError(f'Expected the Round {number} pairing page; its round heading is missing or different.')
    title = next((h.get_text(' ', strip=True) for h in soup.find_all('h2') if 'Pairings/Results' not in h.get_text()), '')
    categories = {category_key(m[0] + m[1]) for m in re.findall(r'\b([BG])\s*0*(\d{1,2})\b', title, re.I)}
    if categories and category_key(category) not in categories:
        raise ValueError(f'Tournament title does not match {category}: {title}')
    candidates = []
    for table in soup.find_all('table'):
        rows = table.find_all('tr')
        if all_rounds_page:
            rows = _rows_of_round([r for r in rows if r.find_parent('table') is table], number)   # not a wrapper table's nested rows
        if not rows:
            continue
        headers = [c.get_text(' ', strip=True) for c in rows[0].find_all(['th', 'td'], recursive=False)]
        if all(headers.count(name) == 1 for name in ('Bo.', 'White', 'Black', 'Result')):
            candidates.append((rows, headers))
    if all_rounds_page and not candidates:
        raise ValueError(f'The page does not list the Round {number} pairings (yet).')
    if len(candidates) != 1:
        raise ValueError('Could not identify one unambiguous individual pairing table. Use CSV override.')
    rows, headers = candidates[0]
    indices = {name: headers.index(name) for name in ('Bo.', 'White', 'Black', 'Result')}
    games, excluded = [], []
    previous_board = None
    for row in rows[1:]:
        cells = row.find_all(['th', 'td'], recursive=False)
        values = [c.get_text(' ', strip=True) for c in cells]
        if values == headers:
            continue
        if len(values) <= max(indices.values()) or any(c.get('colspan', '1') != '1' for c in cells):
            raise ValueError('Unexpected pairing row structure. Use CSV override; no partial list accepted.')
        data = {key: values[index] for key, index in indices.items()}
        if not data['Bo.'].isdigit() or int(data['Bo.']) < 1:
            raise ValueError('Pairing board numbers must be positive printed integers.')
        board = int(data['Bo.'])
        if previous_board is not None and board != previous_board + 1:
            raise ValueError('Pairing board numbers are missing, duplicated, or out of order.')
        previous_board = board
        white, black = data['White'], data['Black']
        non_game = {'bye', 'not paired', 'withdrawn', 'absent'}
        if white.casefold() in non_game or black.casefold() in non_game:
            excluded.append({'table_board': board, 'white': white, 'black': black, 'result': data['Result']})
            continue
        if not white or not black or '\ufffd' in white + black:
            raise ValueError(f'Board {board}: missing or damaged player name. Use CSV override.')
        if excluded:
            raise ValueError('A non-game row occurs between played boards. Manual CSV review is required; boards will not be renumbered.')
        games.append({'board': board, 'white': white, 'black': black})
    if not games:
        raise ValueError('No two-player pairings found for this round.')
    return {'title': title, 'category': category_key(category), 'round': number,
            'boards': games, 'non_game_rows': excluded}


def download(url, session):
    current = url
    for _ in range(5):
        checked_url(current)
        response = session.get(current, timeout=(5, 20), allow_redirects=False,
                               headers={'User-Agent': 'ScoresheetOrganizer/3 (user-requested pairings)'})
        if response.status_code in {301, 302, 303, 307, 308}:
            current = urljoin(current, response.headers['Location'])
            continue
        response.raise_for_status()
        if len(response.content) > 10_000_000:
            raise ValueError('Pairing response is unexpectedly large.')
        return response.content, current
    raise ValueError('Too many redirects fetching pairings.')


def download_round(requested, session, *, category, number, evidence, notify, cancelled):
    """Try a bounded set of official hosts, retaining every failed attempt."""
    parts=urlsplit(requested)
    hosts=list(dict.fromkeys([parts.hostname,'s2.chess-results.com','s3.chess-results.com',
                              'chess-results.com','s1.chess-results.com']))
    failure=None
    for host in hosts:
        if cancelled():raise ValueError('Pairing download cancelled.')
        url=urlunsplit(parts._replace(netloc=host))
        notify(f'Fetching {category} R{number} from {host}...')
        attempt=dict(category=category,round=number,url=url)
        evidence.setdefault('attempts',[]).append(attempt)
        try:
            result=download(url,session)
        except requests.RequestException as exc:
            attempt.update(status='failed',error=str(exc))
            failure=exc
            continue
        attempt['status']='downloaded'
        return result
    raise requests.ConnectionError(f'{category} R{number}: all {len(hosts)} official server attempts failed. Last error: {failure}') from failure


def fetch_pairings(directory, *, links=None, notify=lambda text: None, cancelled=lambda: False):
    directory = Path(directory).resolve()
    report = json.loads((directory / 'run.json').read_text(encoding='utf-8'))
    links = report.get('category_links', {}) if links is None else links
    scopes = list(dict.fromkeys((p['category'], p['round']) for p in report['inputs']))
    urls = [(cat, number, round_url(links.get(cat, ''), number)) for cat, number in scopes]
    destination = directory / f'pairings_{uuid4().hex[:12]}'
    destination.mkdir()
    evidence = {'status': 'fetching', 'fetched_utc': datetime.now(timezone.utc).isoformat(), 'sources': [], 'errors': []}
    try:
        with requests.Session() as session:
            for category, number, requested in urls:
                if cancelled():
                    raise ValueError('Pairing download cancelled.')
                notify(f'Fetching {category} R{number}…')
                html, final_url = download_round(requested,session,category=category,number=number,
                    evidence=evidence,notify=notify,cancelled=cancelled)
                if cancelled():
                    raise ValueError('Pairing download cancelled.')
                if urlsplit(round_url(final_url, number)).path != urlsplit(requested).path:
                    raise ValueError('The server redirected to a different tournament.')
                filename = f'round_{len(evidence["sources"]) + 1:03d}.html'
                (destination / filename).write_bytes(html)
                source = {'requested_url': requested, 'url': final_url, 'html': filename,
                          'sha256': hashlib.sha256(html).hexdigest(), 'category': category, 'round': number}
                evidence['sources'].append(source)
                source.update(parse_pairings(html, category, number))
        target = destination / 'pairings.csv'
        if cancelled():
            raise ValueError('Pairing download cancelled.')
        with target.open('x', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(['category', 'round', 'board', 'white', 'black'])
            for source in evidence['sources']:
                for board in source['boards']:
                    writer.writerow([source['category'], source['round'], board['board'], board['white'], board['black']])
        evidence['status'] = 'complete'
    except Exception as exc:
        evidence['status'] = 'failed'
        evidence['errors'].append(str(exc))
        raise ValueError(f'Pairing download failed: {exc}\nLoad a saved pairing HTML page or CSV in Assign. Evidence: {destination}') from exc
    finally:
        (destination / 'source.json').write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return target, evidence
