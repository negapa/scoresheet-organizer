"""Look again for a sheet on a page the person says has one.

Because the person has confirmed a sheet is there, weaker evidence is acceptable than in the first pass:
the logo-match bar is lowered step by step, the accepted table shape is widened, and finally orientation is taken
from the header lines alone. Sheets that overlap one already on the page are ignored, so nothing is added twice.
"""
from dataclasses import replace
from contextlib import nullcontext

from .desktop_review import overlap_fraction
from .presets import get_preset
from .rcf_detection import RCFProfile, detect_rcf

# (logo score needed, accepted table shape, header-contrast rule, use the logo?)
VARIANTS = (
    dict(logo=.35, aspect=(.5, 1.6), contrast=None, template=True),
    dict(logo=.2, aspect=(.4, 2.2), contrast=-1.0, template=True),
    dict(logo=.2, aspect=(.4, 2.2), contrast=-1.0, template=False),
)


def redetect_page(model, key, lock=None):
    """Add every sheet found on page `key` that is not already there. Returns the new sheet ids ([] if nothing was found)."""
    page = model.pages[key]
    preset = get_preset(page.get('preset_id') or page.get('form_format') or 'rcf')
    if preset.legacy_format != 'rcf':
        raise ValueError('Finding it again works for table-style sheet types only. Draw the border instead.')
    base = RCFProfile.from_preset(preset)
    with lock or nullcontext():
        image = model.page_image(key)
        existing = [s['corners'] for s in model.sheets_on(key) if not s['empty']]
    for variant in VARIANTS:
        profile = replace(base, logo_threshold=variant['logo'], aspect=variant['aspect'],
                          header_contrast=base.header_contrast if variant['contrast'] is None else variant['contrast'],
                          template=base.template if variant['template'] else None)
        found = [s for s in detect_rcf(image, profile).sheets
                 if all(overlap_fraction(s.source_corners.tolist(), c) <= .5 for c in existing)]
        if found:
            with lock or nullcontext():
                added = []
                for sheet in found:
                    # A manual correction may have arrived while detection ran.
                    if any(not s['empty'] and overlap_fraction(sheet.source_corners, s['corners']) > .5
                           for s in model.sheets_on(key)):
                        continue
                    added.append(model.add_sheet(key, sheet.source_corners.tolist(),
                                 [int(v) for v in sheet.board_bbox], detected=sheet))
                return added
    return []
