"""Positional assignment using a downloaded pairing snapshot or manual CSV."""

import csv
import hashlib
import io
import json
from pathlib import Path
from uuid import uuid4

from .review import ReviewSession, missing_packet_key
from .selection import category_key


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_pairings(path):
    raw = Path(path).read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    required = ['category', 'round', 'board', 'white', 'black']
    if reader.fieldnames != required:
        raise ValueError('CSV header must be: category,round,board,white,black')
    groups = {}
    for row in reader:
        line = reader.line_num
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f'CSV line {line}: expected five fields; quote names containing commas.')
        category = category_key(row['category'])
        try:
            round_number, board = int(row['round']), int(row['board'])
        except ValueError as exc:
            raise ValueError(f'CSV line {line}: round and board must be positive integers.') from exc
        white, black = row['white'].strip(), row['black'].strip()
        if not category or min(round_number, board) < 1 or not white or not black:
            raise ValueError(f'CSV line {line}: category, positive round/board, and both player names are required.')
        scope = (category, round_number)
        ordered = groups.setdefault(scope, [])
        if ordered and board != ordered[-1]['board'] + 1:
            expected = ordered[-1]['board'] + 1
            raise ValueError(f'CSV line {line}: {category} R{round_number} expected board {expected}, got {board}. Do not skip, duplicate, or reorder boards.')
        ordered.append({'board': board, 'white': white, 'black': black})
    if not groups:
        raise ValueError('The pairing CSV contains no boards.')
    return groups, raw


def plan_assignment(directory, pairings_path):
    review = ReviewSession(directory)
    groups, raw = read_pairings(pairings_path)
    issues = review.blockers()
    if review.disk is None:
        issues.append('Save the Step 4 review before assigning boards.')
    pending = review.pending_count()
    if pending:
        issues.append(f'{pending} human review decision(s) remain unanswered.')
    scopes = {}
    for pdf in review.report['inputs']:
        key = (category_key(pdf['category']), pdf['round'])
        if not key[0] or type(key[1]) is not int or key[1] < 1:
            raise ValueError('Detection input has unresolved category/round metadata.')
        scopes.setdefault(key, [])
    for packet in review.packets():
        first = review.sheets[packet[0]]
        key = (category_key(first['category']), first['round'])
        if any((category_key(review.sheets[n]['category']), review.sheets[n]['round']) != key for n in packet):
            raise ValueError('A packet crosses category/round boundaries.')
        if key not in scopes:
            raise ValueError('Sheet scope is not present in the input selection.')
        scopes[key].append(packet)
    for (category, number), packets in scopes.items():
        order = review.state.get('packet_order', {}).get(f'{category}:{number}')
        if order is not None:
            by_first = {packet[0]: packet for packet in packets}
            scopes[(category, number)] = [by_first[first] for first in order]
    checks = []
    missing = review.state.get('missing_packets', {})
    valid_slots = {missing_packet_key(c, n, p['board'], slot)
                   for (c, n), boards in groups.items() for p in boards for slot in (1, 2)}
    for key in set(missing) - valid_slots:
        issues.append(f'Missing-packet confirmation {key} is not in this pairing list.')
    positions = {scope: [(pairing, slot) for pairing in boards for slot in (1, 2)
                         if missing_packet_key(*scope, pairing['board'], slot) not in missing]
                 for scope, boards in groups.items()}
    for category, number in dict.fromkeys([*scopes, *groups]):
        key = (category, number)
        packets, pairings = scopes.get(key, []), groups.get(key, [])
        expected = len(positions.get(key, []))
        checks.append({'category': category, 'round': number,
                       'packet_count': len(packets), 'pairing_count': len(pairings),
                       'expected_packet_count': expected,
                       'confirmed_missing_packets': 2 * len(pairings) - expected})
        if key not in groups:
            issues.append(f'{category} R{number}: missing pairing list.')
        elif key not in scopes:
            issues.append(f'{category} R{number}: pairing list has no selected PDFs.')
        elif len(packets) != expected:
            issues.append(f'{category} R{number}: {len(packets)} packets versus {len(pairings)} pairing boards (expected {expected} player packets after confirmed missing slots). Manual review required; no assignment guessed.')
    assignments = []
    if not issues:
        for (category, number), packets in scopes.items():
            for packet, (pairing, slot) in zip(packets, positions[(category, number)]):
                answer = review.state['absences'].get(str(packet[0]))
                assignments.append({'category': category, 'round': number, **pairing,
                    'packet_index': slot,
                    'quality': 'low_quality' if any(review.sheets[n].get('quality') == 'low_quality' for n in packet) else 'detected',
                    'sheet_sequences': packet,
                    'absence_or_early_end': 'confirmed' if answer is True else 'rejected' if answer is False else 'not_flagged',
                    'sheets': [{k: review.sheets[n][k] for k in ('source_pdf', 'source_index', 'page_number', 'sheet_index', 'crop', 'normalized')} for n in packet]})
    return {'schema_version': 1, 'stage': 5, 'status': 'blocked' if issues else 'ready',
            'detection_directory': str(review.directory), 'source_sha256': review.fingerprint,
            'review_sha256': digest(review.disk) if review.disk is not None else None,
            'pairings_path': str(Path(pairings_path).resolve()), 'pairings_sha256': digest(raw),
            'scope_checks': checks, 'confirmed_missing_packets': missing,
            'issues': issues, 'assignments': assignments}


def save_assignment(plan):
    if plan['status'] != 'ready':
        raise ValueError('Resolve all review and count issues before saving assignments.')
    fresh = plan_assignment(plan['detection_directory'], plan['pairings_path'])
    if fresh != plan:
        raise ValueError('Review, detection, or pairings changed. Check the assignment again.')
    target = Path(plan['detection_directory']) / f'assignments_{uuid4().hex[:12]}.json'
    with target.open('x', encoding='utf-8') as handle:
        json.dump(plan, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    return target
