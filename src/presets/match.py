"""Decide which preset a PDF uses. Thresholds live in presets/match_config.json."""
import json
from .registry import ROOT, all_presets

LEGACY_DETECTORS = ('rcf-60', 'asian-youth')


def load_config():
    return json.loads((ROOT / 'match_config.json').read_text(encoding='utf-8'))


def decide(scores, config=None):
    """scores: {preset_id: 0..1}. Returns status 'auto' | 'choose' | 'none' with the top candidates."""
    config = config or load_config()
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    top3 = [{'preset_id': k, 'score': round(v, 3)} for k, v in ranked[:3]]
    if not ranked or ranked[0][1] < config['none']:
        return {'status': 'none', 'preset_id': None, 'candidates': top3}
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if ranked[0][1] >= config['auto_accept'] and ranked[0][1] - second >= config['margin']:
        return {'status': 'auto', 'preset_id': ranked[0][0], 'candidates': top3}
    return {'status': 'choose', 'preset_id': None, 'candidates': top3}


def score_builtin_presets(images, user_root=None):
    """Coarse scores from the existing detectors' verified evidence.

    User presets currently score 0: scoring them needs the generalised template
    orientation and table detection planned for the wizard stage.
    """
    from ..format_profiles import format_evidence
    evidence, rcf_hint = format_evidence(images)
    presets, _ = all_presets(user_root)
    scores = {pid: 0.0 for pid in presets}
    if evidence == {'rcf'}:
        scores['rcf-60'] = 0.95
    elif evidence == {'notch'} and not rcf_hint:
        scores['asian-youth'] = 0.95
    elif evidence:                       # conflicting evidence: ambiguous
        scores['rcf-60'] = scores['asian-youth'] = 0.6
    return scores


def score_user_preset(images, preset):
    """Fraction of sample pages where the preset's own detector finds oriented, header-verified sheets."""
    from ..rcf_detection import RCFProfile, detect_rcf
    if preset.engine != 'table' or not images:
        return 0.0
    profile = RCFProfile.from_preset(preset)
    good = 0
    for image in images:
        try:
            sheets = detect_rcf(image, profile).sheets
        except (ValueError, RuntimeError):
            continue
        verified = [s for s in sheets if s.header_verified]
        # Template-confirmed orientation is strong evidence; header-only is weaker.
        strong = all(s.orientation_signal == 'three-filled-header-cells' or
                     (preset.orientation.get('method') == 'template' and s.orientation_signal == 'knight-color-template')
                     for s in verified)
        if verified and len(verified) == len(sheets):
            good += 1.0 if strong else 0.75
    return round(good / len(images), 3)


def match_presets(images, user_root=None, config=None):
    scores = score_builtin_presets(images, user_root)
    presets, _ = all_presets(user_root)
    for pid, preset in presets.items():
        if pid not in LEGACY_DETECTORS:     # the two original forms are scored from their detectors' evidence above
            scores[pid] = min(0.95, score_user_preset(images, preset))
    return decide(scores, config)
