"""Sheet preset data model. Coordinates are normalised 0..1 on the canonical upright sheet."""
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1
ENGINES = ('table', 'notch')           # 'table' = RCF-style table-anchored detector
LEGACY_FORMAT = {'table': 'rcf', 'notch': 'notch'}


@dataclass(frozen=True)
class GridSpec:
    """Uniform move grid: `blocks` columns of `rows` rows each."""
    blocks: int = 3
    rows: int = 20
    first_moves: tuple = (1, 21, 41)

    @property
    def total_moves(self):
        return self.blocks * self.rows


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    engine: str
    revision: int
    builtin: bool
    canonical: tuple                      # (width, height) in pixels
    grid: GridSpec
    continuation_first_move: int
    board_number: dict                    # {location, box, cell?, ink, expected_range}
    orientation: dict                     # {method, min_score, tie_margin, templates:[{asset,...}]}
    engine_params: dict = field(default_factory=dict)
    page: dict = field(default_factory=lambda: {'sheets_per_page': 2, 'arrangement': 'side_by_side'})
    match_signature: dict = field(default_factory=dict)
    notes: str = ''
    directory: Any = None                 # folder holding assets; set by the registry/loader

    @property
    def total_moves(self):
        return self.grid.total_moves

    @property
    def legacy_format(self):
        return LEGACY_FORMAT[self.engine]

    def board_box_px(self):
        w, h = self.canonical
        x0, y0, x1, y1 = self.board_number['box']
        return [round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h)]

    def asset_path(self, name):
        if self.directory is None:
            raise ValueError('Preset has no folder; assets are unavailable.')
        return self.directory / name

    def to_dict(self):
        blocks = [{'first_move': f, 'rows': self.grid.rows} for f in self.grid.first_moves]
        return {'schema_version': SCHEMA_VERSION, 'id': self.id, 'name': self.name, 'engine': self.engine,
                'revision': self.revision, 'builtin': self.builtin, 'page': self.page,
                'canonical': {'width': self.canonical[0], 'height': self.canonical[1]},
                'grid': {'total_moves': self.total_moves, 'blocks': blocks,
                         'continuation_first_move': self.continuation_first_move},
                'orientation': self.orientation, 'board_number': self.board_number,
                'engine_params': self.engine_params, 'match_signature': self.match_signature,
                'notes': self.notes}


def preset_from_dict(data, directory=None):
    """Build a Preset from validated JSON data (call validate_preset first)."""
    blocks = data['grid']['blocks']
    grid = GridSpec(blocks=len(blocks), rows=blocks[0]['rows'],
                    first_moves=tuple(b['first_move'] for b in blocks))
    return Preset(id=data['id'], name=data['name'], engine=data['engine'], revision=data['revision'],
                  builtin=bool(data.get('builtin', False)),
                  canonical=(data['canonical']['width'], data['canonical']['height']), grid=grid,
                  continuation_first_move=data['grid'].get('continuation_first_move', grid.total_moves + 1),
                  board_number=data['board_number'], orientation=data['orientation'],
                  engine_params=data.get('engine_params', {}), page=data.get('page', {}),
                  match_signature=data.get('match_signature', {}), notes=data.get('notes', ''),
                  directory=directory)
