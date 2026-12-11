"""Conservative, bounded PDF classification; detection remains profile-specific."""
from dataclasses import dataclass
from .pdf_io import render_pdf
from .rcf_detection import RCFProfile, detect_rcf
from .detection import DetectionConfig, detect_scoresheets

FORMAT_LABELS = {'unknown': 'Format unknown', 'notch': 'Asian Youth', 'rcf': 'RCF'}

@dataclass(frozen=True)
class FormatChoice:
    form_format: str
    reason: str


def format_evidence(images):
    """Which built-in detectors verify these pages: ({'rcf','notch'} subset, rcf_hint)."""
    evidence = set()
    rcf_hint = False
    for image in images:
        rcf = detect_rcf(image)
        rcf_hint |= bool(rcf.sheets) or any(
            max(candidate.get('logo_scores', [0]), default=0) >= RCFProfile().logo_threshold
            for candidate in rcf.rejected)
        if any(sheet.orientation_signal == 'knight-color-template' and sheet.header_verified
               for sheet in rcf.sheets):
            evidence.add('rcf')
        # Run the unchanged notch detector explicitly, independent of app defaults.
        if detect_scoresheets(image, DetectionConfig()).sheets:
            evidence.add('notch')
    return evidence, rcf_hint


def classify_pages(images):
    evidence, rcf_hint = format_evidence(images)
    if evidence == {'rcf'}:
        return FormatChoice('rcf', 'Knight color/template and 60-move header/grid verified.')
    if evidence == {'notch'} and not rcf_hint:
        return FormatChoice('notch', 'Notched sheet geometry verified.')
    return FormatChoice('unknown', 'Conflicting or insufficient format evidence. Choose a format with Edit.')


def classify_pdf(path, pages, cancelled=lambda: False):
    def images():
        for page in render_pdf(path, dpi=150, pages=range(1, min(pages, 3) + 1)):
            if cancelled():
                return
            yield page.image
    return classify_pages(images())
