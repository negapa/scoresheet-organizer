"""PDF selection metadata; no rendering, OCR, or pairing downloads."""

from dataclasses import asdict, dataclass
from pathlib import Path
import os
import re
from urllib.parse import parse_qs, urlsplit

import pymupdf

CHESS_RESULTS_HOSTS = {'chess-results.com', 'www.chess-results.com',
                       's1.chess-results.com', 's2.chess-results.com', 's3.chess-results.com'}


def category_key(value: str) -> str:
    """Canonical category: B08/G12 (age groups) or O1700/W2000 (rating sections; "U1700" means Open under 1700)."""
    value = " ".join(value.split()).upper()
    age = re.fullmatch(r"([BG])0*(\d+)", value)
    if age:
        return f"{age[1]}{int(age[2]):02d}"
    rating = re.fullmatch(r"([OUW])\s*0*(\d{3,4})", value)
    if rating:
        return f"{'W' if rating[1] == 'W' else 'O'}{int(rating[2])}"
    return value


@dataclass
class SelectedPdf:
    path: str
    pages: int
    category: str = ""
    round: int | None = None
    parse_issue: str = ""
    form_format: str = "notch"  # Old saved runs used only this profile.
    format_manual: bool = False
    format_reason: str = ""
    preset_id: str = ""          # sheet preset for this PDF; empty = the built-in for form_format


_SEP = r"[\W_]*"
# Age groups (B12, G18) and rating sections (O1700 = Open, W2000 = Women; U1700 is read as O1700).
_CATEGORY = rf"(?:(?P<g>[BG]){_SEP}(?P<age>[0-9]{{1,2}})|(?P<r>[OUW]){_SEP}(?P<rating>[0-9]{{3,4}}))"
_ROUND = rf"R(?:OUND)?{_SEP}(?P<round>[0-9]{{1,2}})"


def _category_of(match) -> str:
    return category_key(match["g"] + match["age"] if match["g"] else match["r"] + match["rating"])
_PAIR = re.compile(rf"(?<![A-Za-z0-9]){_CATEGORY}{_SEP}{_ROUND}(?![A-Za-z0-9])", re.I)
_CAT_TOKEN = re.compile(rf"(?<![A-Za-z0-9]){_CATEGORY}(?![A-Za-z0-9])", re.I)
_ROUND_TOKEN = re.compile(rf"(?<![A-Za-z0-9]){_ROUND}(?![A-Za-z0-9])", re.I)


def parse_metadata(path: str | Path) -> tuple[str, int | None, str]:
    """Use bounded filename tokens and exact category/round directory names.

    Conflicting evidence is left for a person, including filename vs folder.
    Arbitrary letters/digits are never discarded to force a match.
    """
    path = Path(path)
    categories, rounds = set(), set()
    for match in _PAIR.finditer(path.stem):
        categories.add(_category_of(match))
        rounds.add(int(match["round"]))
    remainder = _PAIR.sub(" ", path.stem)
    for match in _CAT_TOKEN.finditer(remainder):
        categories.add(_category_of(match))
    for match in _ROUND_TOKEN.finditer(remainder):
        rounds.add(int(match["round"]))
    for parent in path.parents:
        category = re.fullmatch(_CATEGORY, parent.name, re.I)
        number = re.fullmatch(_ROUND, parent.name, re.I)
        if category:
            categories.add(_category_of(category))
        if number:
            rounds.add(int(number["round"]))
    if len(categories) > 1 or len(rounds) > 1 or 0 in rounds or any(re.fullmatch(r"[BG]00", c) for c in categories):
        return "", None, "Conflicting or invalid category/round; assign manually."
    category = next(iter(categories), "")
    number = next(iter(rounds), None)
    issue = "" if category and number else "Couldn't identify category/round for this file; assign manually."
    return category, number, issue


def discover_pdfs(folder: str | Path) -> tuple[list[Path], list[str]]:
    """Recursively find PDFs, reporting inaccessible directories instead of hiding them."""
    root = Path(folder).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a folder: {root}")
    paths, errors = [], []
    for directory, _, filenames in os.walk(root, onerror=lambda exc: errors.append(str(exc)), followlinks=False):
        paths.extend(Path(directory) / name for name in filenames if Path(name).suffix.lower() == ".pdf")
    def natural_key(path):
        return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                     for part in re.split(r"([0-9]+)", str(path.relative_to(root))))
    return sorted(paths, key=natural_key), errors


def inspect_pdf(path: str | Path) -> SelectedPdf:
    source = Path(path).expanduser().resolve(strict=True)
    with pymupdf.open(source) as doc:
        if not doc.is_pdf or doc.needs_pass or len(doc) == 0:
            raise ValueError("Choose a nonempty, unlocked PDF.")
        pages = len(doc)
    category, round_number, issue = parse_metadata(source)
    return SelectedPdf(str(source), pages, category, round_number, issue)


def validate_link(value: str) -> str:
    value = value.strip()
    try:
        url = urlsplit(value)
        query = parse_qs(url.query)
        valid = (url.scheme in {"http", "https"}
                 and url.hostname in CHESS_RESULTS_HOSTS
                 and not url.username and not url.password and url.port in {None, 80, 443}
                 and (re.search(r"/tnr\d+\.aspx$", url.path, re.I)
                      or (url.path.lower() == "/turnier.aspx"
                          and any(v.isdigit() for v in query.get("tnr", [])))
                      or (url.path.lower().endswith('/tnrwz.aspx')
                          and any(v.isdigit() for v in query.get('tno', [])))))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Paste a chess-results.com tournament URL (tnr123.aspx or Turnier.aspx?tnr=123).")
    return value


def selection_manifest(pdfs: list[SelectedPdf], links: dict[str, str]) -> dict:
    if not pdfs:
        raise ValueError("Add at least one PDF.")
    records = []
    categories = {}
    for pdf in pdfs:
        if pdf.form_format not in {"notch", "rcf"}:
            raise ValueError(f"Choose a format for {Path(pdf.path).name} with Edit.")
        category = category_key(pdf.category)
        if not category or pdf.parse_issue or pdf.round is None:
            raise ValueError(f"Assign category and round manually for {Path(pdf.path).name}.")
        if type(pdf.round) is not int or pdf.round < 1:
            raise ValueError("Round must be a positive integer.")
        categories[category] = validate_link(links.get(category, ""))
        records.append({**asdict(pdf), "category": category})
    return {"schema_version": 1, "pdfs": records, "category_links": categories}
