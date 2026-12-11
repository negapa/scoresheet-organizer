"""Russian Federation detector used by the shared selection and detection flow.

Run: python -m src.rcf_detection PDFs/*.pdf --debug PATH
The table is the geometric anchor; knight color/template establishes orientation.
Coordinates include a reference-derived paper envelope plus generous crop padding.
"""
from dataclasses import dataclass
from pathlib import Path
import argparse
import json
import cv2
import numpy as np
from .detection import DetectionConfig, DetectedSheet, DetectionResult, isolate_grid_lines, _save_rgb, _intersection
def _ordered_quad(points):
    points = np.asarray(points, np.float32)
    center = points.mean(axis=0)
    points = points[np.argsort(np.arctan2(points[:, 1] - center[1], points[:, 0] - center[0]))]
    return np.roll(points, -int(np.argmin(points.sum(axis=1))), axis=0)

from .pdf_io import render_pdf

UNIT = np.float32([[0,0],[1,0],[1,1],[0,1]])


def _table_overlap(first, second):
    a, b = np.float32(first), np.float32(second)
    area, _ = cv2.intersectConvexConvex(a, b)
    return area / max(1., min(abs(cv2.contourArea(a)), abs(cv2.contourArea(b))))


def board_area(table, width=1000):
    """Full sheet header, ending exactly at the normalized table's top edge."""
    table = np.asarray(table)
    bottom = int(np.floor(min(table[0, 1], table[1, 1])))
    return [0, 0, width, bottom]

def _nested_tuple(value):
    return None if value is None else tuple(tuple(row) for row in value)


def _board_override(preset, params):
    """Canonical-pixel board box for presets whose number is not simply 'the whole header'."""
    if params.get('board_area') == 'header':
        return None
    x0, y0, x1, y1 = preset.board_number['box']
    w, h = preset.canonical
    if preset.board_number['location'] == 'table_cell':
        # Table-unit box -> canonical pixels through the (axis-aligned) normalised table.
        profile = RCFProfile(paper_override=_nested_tuple(params.get('paper_bounds')),
                             vertical_padding_pct=params.get('vertical_padding_pct', 9.0),
                             horizontal_padding_pct=params.get('horizontal_padding_pct', 3.0), width=w, height=h)
        t = profile.normalized_table
        lo, hi = t[0], t[2]
        return (round(lo[0] + (hi[0] - lo[0]) * x0), round(lo[1] + (hi[1] - lo[1]) * y0),
                round(lo[0] + (hi[0] - lo[0]) * x1), round(lo[1] + (hi[1] - lo[1]) * y1))
    return (round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h))


def _template_spec(preset):
    for t in preset.orientation.get('templates', []):
        if 'search_box' in t:
            return (str(preset.asset_path(t['asset'])), tuple(t['search_box']), t.get('color_hint', 'any'), float(t['width_px']),
                    float(t['height_px']) if t.get('height_px') else None,
                    float(t['page_width_fraction']) if t.get('page_width_fraction') else None)
    return None


@dataclass(frozen=True)
class RCFProfile:
    width: int = 1000
    height: int = 1400
    vertical_padding_pct: float = 9.0
    horizontal_padding_pct: float = 3.0
    logo_threshold: float = .62
    move_start_fraction: float = .16
    rows: int = 20
    blocks: int = 3
    header_separators: int = 2          # printed lines between the table top and the first move row
    header_window: tuple = (85/799, 185/799)   # where the first move row may start, as a table fraction
    aspect: tuple = (.65, 1.03)         # accepted table width/height
    header_contrast: float = .12        # how much clearer the move columns' lines are than the header's; -1 skips the test
    paper_override: tuple = None        # 4 corners of the paper in table-unit coordinates
    board_override: tuple = None        # board-number box (x0,y0,x1,y1) in canonical pixels
    board_cell: tuple = None            # (u0,v0,u1,v1): the board-number cell as fractions of the header-fields box above the table
    template: tuple = None              # (path, (x0,y0,x1,y1) search box in table units, color, width_px)
    filled_header_cells: bool = False   # WACC: three repeated, solid Black column-title cells

    def __post_init__(self):
        if type(self.width) is not int or type(self.height) is not int or min(self.width,self.height)<100:
            raise ValueError('Canonical dimensions must be at least 100 pixels.')
        if not 8 <= self.vertical_padding_pct <= 20 or not 0 <= self.horizontal_padding_pct <= 10:
            raise ValueError('RCF needs generous vertical padding (8-20%) and 0-10% horizontal padding.')
        if not .02 < self.move_start_fraction < .45:
            raise ValueError('Invalid reference header height.')
        if not 0 < self.logo_threshold < 1:
            raise ValueError('Invalid logo threshold.')
        if not (10 <= self.rows <= 60 and 1 <= self.blocks <= 6):
            raise ValueError('Invalid move grid.')
        if not (0.01 < self.header_window[0] < self.header_window[1] < 0.45):
            raise ValueError('Invalid header window.')
        if not (0.2 < self.aspect[0] < self.aspect[1] < 3):
            raise ValueError('Invalid table aspect range.')

    @classmethod
    def from_preset(cls, preset):
        """Profile values come from the preset; engine_params hold the table-detector extras."""
        params = preset.engine_params
        return cls(width=preset.canonical[0], height=preset.canonical[1],
                   vertical_padding_pct=params.get('vertical_padding_pct', cls.vertical_padding_pct),
                   horizontal_padding_pct=params.get('horizontal_padding_pct', cls.horizontal_padding_pct),
                   logo_threshold=preset.orientation.get('min_score', cls.logo_threshold),
                   move_start_fraction=params.get('move_start_fraction', cls.move_start_fraction),
                   rows=preset.grid.rows, blocks=preset.grid.blocks,
                   header_separators=params.get('header_separators', cls.header_separators),
                   header_window=tuple(params.get('header_window', cls.header_window)),
                   aspect=tuple(params.get('aspect', cls.aspect)),
                   header_contrast=float(params.get('header_contrast', cls.header_contrast)),
                   paper_override=_nested_tuple(params.get('paper_bounds')),
                   board_override=_board_override(preset, params),
                   board_cell=tuple(params['board_cell']['box']) if params.get('board_cell', {}).get('relative_to') == 'header_box' else None,
                   template=_template_spec(preset),
                   filled_header_cells=params.get('filled_header_cells', False))

    @property
    def paper_bounds(self):
        # Reference green boundary relative to blue table, perspective coordinates.
        if self.paper_override is not None:
            return np.float32(self.paper_override)
        return np.float32([[-60/890,-260/1020],[940/890,-260/1020],
                           [940/890,1140/1020],[-60/890,1140/1020]])

    @property
    def envelope(self):
        paper=self.paper_bounds.copy()
        dx=(paper[1,0]-paper[0,0])*self.horizontal_padding_pct/100
        dy=(paper[3,1]-paper[0,1])*self.vertical_padding_pct/100
        paper += np.float32([[-dx,-dy],[dx,-dy],[dx,dy],[-dx,dy]])
        return paper

    @property
    def normalized_table(self):
        e=self.envelope
        return (UNIT-e[0])/(e[2]-e[0])*np.float32([self.width-1,self.height-1])

    @property
    def board_bbox(self):
        if self.board_override is not None:
            return list(self.board_override)
        return board_area(self.normalized_table, self.width)


def _colors(image):
    hsv=cv2.cvtColor(image,cv2.COLOR_RGB2HSV)
    h,s,v=cv2.split(hsv)
    red=(((h<15)|(h>165))&(s>70)&(v>45)).astype(np.float32)
    blue=((h>85)&(h<125)&(s>60)&(v>60)).astype(np.float32)
    return np.dstack((red,blue))


def template_score(image,table,spec):
    """Find a user-defined printed element (logo strip, form title) inside its search box; 0..1."""
    path,(sx0,sy0,sx1,sy1),color,width_px,*rest=spec
    height_px=rest[0] if rest and rest[0] else None
    canvas=np.float32([[90,320],[689,320],[689,1119],[90,1119]])
    view=cv2.warpPerspective(image,cv2.getPerspectiveTransform(table,canvas),(780,1360),borderValue=(255,255,255))
    x0,x1=int(max(0,90+599*sx0)),int(min(780,90+599*sx1))
    y0,y1=int(max(0,320+799*sy0)),int(min(1360,320+799*sy1))
    if x1-x0<8 or y1-y0<8:
        return 0.0
    region=view[y0:y1,x0:x1]
    template=cv2.imread(path)
    if template is None:
        raise ValueError('Missing orientation template.')
    template=cv2.cvtColor(template,cv2.COLOR_BGR2RGB)
    red_blue=color=='red_blue'
    if red_blue:
        template,region=_colors(template),_colors(region)
    else:
        # Greyscale correlation (not thresholded ink): robust to faint or coloured logos and to scan contrast.
        template,region=cv2.cvtColor(template,cv2.COLOR_RGB2GRAY),cv2.cvtColor(region,cv2.COLOR_RGB2GRAY)
    best=0.0
    for factor in (.7,.8,.9,1.,1.1,1.2,1.3):
        width=max(6,round(width_px*factor))
        # The table is stretched into a fixed 599 x 799 view, so a mark is stretched by different amounts across and
        # down; the stored height says how tall it appears there (older presets keep the template's own proportions).
        height=max(6,round(height_px*factor)) if height_px else max(6,round(width*template.shape[0]/template.shape[1]))
        if height>=region.shape[0] or width>=region.shape[1]:
            continue
        scaled=cv2.resize(template,(width,height),interpolation=cv2.INTER_AREA)
        if red_blue:
            scores=cv2.matchTemplate(region,scaled,cv2.TM_CCORR_NORMED)
            _,score,_,(x,y)=cv2.minMaxLoc(scores)
            ink=region[y:y+height,x:x+width].sum(axis=(0,1))
            if min(ink)<.015*height*width:
                continue
        else:
            if float(scaled.std())<10:      # a blank template matches everything equally
                continue
            scores=cv2.matchTemplate(region,scaled,cv2.TM_CCOEFF_NORMED)
            _,score,_,_=cv2.minMaxLoc(scores)
        best=max(best,float(score))
    return max(0.0,best)


def page_orientation_scores(image,spec):
    """How well the logo strip is found along the top of the page in each of the four upright candidates.

    Index i is the score when the page is turned i quarter-turns clockwise (so the best index times 90 is the
    clockwise rotation that makes the sheet upright, as in DetectedSheet.rotation_clockwise). The strip may be
    anywhere along the top and a little off in size or tilt, so it does not depend on finding the table first.
    """
    path=spec[0]
    fraction=spec[5] if len(spec)>5 else None
    if not fraction:
        return None
    template=cv2.imread(path,cv2.IMREAD_GRAYSCALE)
    if template is None or float(template.std())<10:
        return None
    scores=[]
    for quarter_turns in range(4):
        turned=np.rot90(image,k=-quarter_turns)
        gray=cv2.cvtColor(np.ascontiguousarray(turned),cv2.COLOR_RGB2GRAY)
        scale=640/gray.shape[1]
        small=cv2.resize(gray,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
        top=small[:max(40,int(small.shape[0]*.35))]
        best=0.0
        for factor in (.8,.9,1.,1.1,1.25):
            width=max(16,round(640*fraction*factor))
            height=max(6,round(width*template.shape[0]/template.shape[1]))
            if height>=top.shape[0] or width>=top.shape[1]:
                continue
            scaled=cv2.resize(template,(width,height),interpolation=cv2.INTER_AREA)
            _,score,_,_=cv2.minMaxLoc(cv2.matchTemplate(top,scaled,cv2.TM_CCOEFF_NORMED))
            best=max(best,float(score))
        scores.append(max(0.0,best))
    return scores


def _board_cell_from_header_box(profile,boxes,transform,default):
    """The board-number cell, located from the header-fields box that sits above the table (so scans that differ a little in
    margins or tilt still crop the right cell). `boxes` are table-unlike quads in page pixels; `transform` maps page to the
    upright sheet. Falls back to the sheet type's fixed box when no such box is found."""
    if profile.board_cell is None or not boxes:
        return default
    table=profile.normalized_table
    best=None
    for quad in boxes:
        mapped=cv2.perspectiveTransform(np.float32(quad)[None],transform)[0]
        x0,y0=mapped.min(axis=0); x1,y1=mapped.max(axis=0)
        wide=(x1-x0)>=.7*(table[1][0]-table[0][0])
        above=y1<=table[0][1]+.04*profile.height and y0>=0
        if wide and above and (best is None or y1>best[3]):
            best=(x0,y0,x1,y1)
    if best is None:
        return default
    x0,y0,x1,y1=best
    u0,v0,u1,v1=profile.board_cell
    box=[int(round(x0+(x1-x0)*u0)),int(round(y0+(y1-y0)*v0)),int(round(x0+(x1-x0)*u1)),int(round(y0+(y1-y0)*v1))]
    box=[max(0,box[0]),max(0,box[1]),min(profile.width,box[2]),min(profile.height,box[3])]
    return box if box[2]-box[0]>=20 and box[3]-box[1]>=10 else default


def _clockwise_rotation(table):
    angle=np.degrees(np.arctan2(table[1,1]-table[0,1],table[1,0]-table[0,0]))
    return int(-round(float(angle)/90)*90)%360


def knight_score(image,table,profile=None):
    """Match red/blue knight shapes above the canonical top-left table corner."""
    if profile is not None and profile.template is not None:
        return template_score(image,table,profile.template)
    canvas=np.float32([[90,320],[689,320],[689,1119],[90,1119]])
    warp=cv2.getPerspectiveTransform(table,canvas)
    view=cv2.warpPerspective(image,warp,(780,1360),borderValue=(255,255,255))
    region=view[15:305,35:295]
    from .presets import get_preset
    template=cv2.imread(str(get_preset('rcf-60').asset_path('knight.png')))
    if template is None:
        raise ValueError('Missing RCF knight template.')
    template=_colors(cv2.cvtColor(template,cv2.COLOR_BGR2RGB))
    colored=_colors(region)
    best=0.0
    for width in range(45,116,10):
        scaled=cv2.resize(template,(width,round(width*template.shape[0]/template.shape[1])))
        if scaled.shape[0]>=region.shape[0]:
            continue
        scores=cv2.matchTemplate(colored,scaled,cv2.TM_CCORR_NORMED)
        _,score,_,location=cv2.minMaxLoc(scores)
        x,y=location
        patch=colored[y:y+scaled.shape[0],x:x+scaled.shape[1]]
        # Both colors required; blue handwriting or sponsor logos are insufficient.
        if min(patch.sum(axis=(0,1))) < .015*patch.shape[0]*patch.shape[1]:
            continue
        best=max(best,float(score))
    return best


def _refine_table(image,table,threshold_offset=15):
    """Fit four printed border lines, removing perspective left by min-area boxes."""
    target=np.float32([[0,0],[599,0],[599,799],[0,799]])
    warp=cv2.getPerspectiveTransform(table,target)
    view=cv2.warpPerspective(image,warp,(600,800))
    gray=cv2.cvtColor(view,cv2.COLOR_RGB2GRAY)
    ink=cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,35,threshold_offset)
    segments=cv2.HoughLinesP(ink,1,np.pi/720,100,minLineLength=250,maxLineGap=25)
    if segments is None:
        return table
    horizontal=[];vertical=[]
    for x0,y0,x1,y1 in segments[:,0]:
        dx,dy=x1-x0,y1-y0
        if abs(dx)>250 and abs(dy)<abs(dx)*.15:
            horizontal.append(np.float32([[x0,y0],[x1,y1]]))
        if abs(dy)>350 and abs(dx)<abs(dy)*.15:
            vertical.append(np.float32([[x0,y0],[x1,y1]]))
    borders=[]
    for lines,axis,limit,first in [(horizontal,1,800,True),(horizontal,1,800,False),
                                   (vertical,0,600,True),(vertical,0,600,False)]:
        eligible=[line for line in lines if (line[:,axis].mean()<limit*.09 if first else line[:,axis].mean()>limit*.91)]
        if not eligible:
            return table
        extreme=(min if first else max)(line[:,axis].mean() for line in eligible)
        points=np.concatenate([line for line in eligible if abs(line[:,axis].mean()-extreme)<5])
        vx,vy,x,y=cv2.fitLine(points,cv2.DIST_HUBER,0,.01,.01).ravel()
        borders.append((np.float32([x,y]),np.float32([x+vx*1000,y+vy*1000])))
    top,bottom,left,right=borders
    corners=[_intersection(*top,*left),_intersection(*top,*right),
             _intersection(*bottom,*right),_intersection(*bottom,*left)]
    if any(point is None for point in corners):
        return table
    quad=np.float32(corners)
    if not cv2.isContourConvex(quad) or quad.min()<-15 or quad[:,0].max()>615 or quad[:,1].max()>815:
        return table
    return cv2.perspectiveTransform(quad[None],np.linalg.inv(warp))[0]


def _horizontal_lines(image,table,threshold_offset=15):
    """y positions (0..799) of the long horizontal lines inside the table, with the table stretched to 600 x 800."""
    view=cv2.warpPerspective(image,cv2.getPerspectiveTransform(table,np.float32([[0,0],[599,0],[599,799],[0,799]])),(600,800))
    gray=cv2.cvtColor(view,cv2.COLOR_RGB2GRAY)
    ink=cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,35,threshold_offset)
    horizontal=np.zeros_like(ink)
    for angle in (-3,-1.5,0,1.5,3):
        rise=round(np.tan(np.deg2rad(angle))*64)
        kernel=np.zeros((abs(rise)+1,65),np.uint8)
        cv2.line(kernel,(0,max(0,-rise)),(64,max(0,rise)),1,1)
        horizontal |= cv2.morphologyEx(ink,cv2.MORPH_OPEN,kernel)
    horizontal=cv2.dilate(horizontal,np.ones((7,1),np.uint8))
    projection=(horizontal[:,12:-12]>0).mean(axis=1)
    peaks=np.flatnonzero(projection>.5)
    if not len(peaks):
        return np.array([])
    groups=np.split(peaks,np.where(np.diff(peaks)>3)[0]+1)
    return np.array([float(np.average(g,weights=projection[g])) for g in groups if len(g)])


def _trim_table_bottom(image,table,profile):
    """Cut off anything below the last move row.

    Where the move grid touches the box under it (signatures) the detected table is too tall: every row line is
    there and evenly spaced, but the rows end well above the bottom edge. Rows are equal in height, so the
    start and last line that make `rows` equal intervals out of the lines found tell where the grid really ends.
    """
    lines=_horizontal_lines(image,table)
    if len(lines)<profile.rows:
        return table
    low,high=(f*799 for f in profile.header_window)
    best=None
    for start in lines[(lines>low)&(lines<high)]:
        for bottom in lines[lines>799*.7]:
            spacing=(bottom-start)/profile.rows
            if spacing<12:
                continue
            errors=np.array([np.min(abs(lines-(start+spacing*i)))/spacing for i in range(profile.rows+1)])
            hits=int((errors<.25).sum())
            if hits>=profile.rows and (best is None or (hits,-abs(799-bottom))>best[0]):
                best=((hits,-abs(799-bottom)),float(bottom))
    if best is None or best[1]>=799*.97:
        return table
    fraction=min(1.0,(best[1]+3)/799)          # the border itself sits a few pixels below the line centre
    trimmed=table.copy()
    trimmed[2]=table[1]+(table[2]-table[1])*fraction
    trimmed[3]=table[0]+(table[3]-table[0])*fraction
    return trimmed


def _separate_move_grid(image, table, profile, *, relaxed=False):
    """Locate the repeated move rows when header/signature boxes touch the grid.

    WACC header fields can join the grid into one contour. Fitting only near the
    contour's top mistakes those fields for move rows and can cut off real moves.
    Require the full repeated row sequence and its preceding column-title row.
    """
    if profile.board_cell is None or profile.header_separators != 0:
        return table
    lines = _horizontal_lines(image, table, threshold_offset=3 if relaxed else 15)
    lines = np.unique(np.r_[0., lines, 799.])
    view = cv2.warpPerspective(image, cv2.getPerspectiveTransform(table, np.float32([[0,0],[599,0],[599,799],[0,799]])), (600,800))
    gray = cv2.cvtColor(view, cv2.COLOR_RGB2GRAY)
    _, dark = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    title_rows = profile.move_start_fraction * profile.rows / (1 - profile.move_start_fraction)
    best = None
    for start in lines[(lines > 12) & (lines < 799 * .45)]:
        for bottom in lines[lines > 799 * .65]:
            spacing = (bottom - start) / profile.rows
            if spacing < 12:
                continue
            errors = np.array([np.min(abs(lines - (start + spacing * i))) / spacing for i in range(profile.rows + 1)])
            row_tolerance = .32 if relaxed else .22
            hits = int((errors < row_tolerance).sum())
            if hits < profile.rows:
                continue
            expected_top = start - spacing * title_rows
            preceding = lines[(lines < start - spacing * .3) & (abs(lines - expected_top) < spacing * .4)]
            if not len(preceding):
                continue
            top = float(preceding[np.argmin(abs(preceding - expected_top))])
            # WACC prints dark White/Black column titles. This distinguishes
            # their row from player fields or an ordinary empty move row.
            title_ink = float(np.median((dark[max(0, int(top)+3):max(1, int(start)-3), 12:-12] > 0).mean(axis=1))) if start-top > 8 else 0.
            body_lines = lines[(lines > start + spacing * .25) & (lines < bottom - spacing * .25)]
            ticks = start + spacing * np.arange(profile.rows + 1)
            extra = sum(float(np.min(abs(ticks-line))) / spacing > row_tolerance + .03 for line in body_lines)
            score = (title_ink > .2, -extra, hits, float(bottom), -float(np.minimum(errors, .3).mean()), -abs(top - expected_top) / spacing)
            if best is None or score > best[0]:
                best = (score, top, float(bottom))
    if best is None:
        return table
    _, top, bottom = best
    trimmed = table.copy()
    trimmed[0] = table[0] + (table[3] - table[0]) * top / 799
    trimmed[1] = table[1] + (table[2] - table[1]) * top / 799
    trimmed[2] = table[1] + (table[2] - table[1]) * bottom / 799
    trimmed[3] = table[0] + (table[3] - table[0]) * bottom / 799
    return trimmed


def _rcf_header(image,table,profile=None,threshold_offset=15):
    profile=profile or RCFProfile()
    rows,blocks=profile.rows,profile.blocks
    low,high=(f*799 for f in profile.header_window)
    target=np.float32([[0,0],[599,0],[599,799],[0,799]])
    view=cv2.warpPerspective(image,cv2.getPerspectiveTransform(table,target),(600,800))
    gray=cv2.cvtColor(view,cv2.COLOR_RGB2GRAY)
    ink=cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,35,threshold_offset)
    horizontal=np.zeros_like(ink)
    for angle in (-3,-1.5,0,1.5,3):
        rise=round(np.tan(np.deg2rad(angle))*64)
        kernel=np.zeros((abs(rise)+1,65),np.uint8)
        cv2.line(kernel,(0,max(0,-rise)),(64,max(0,rise)),1,1)
        horizontal |= cv2.morphologyEx(ink,cv2.MORPH_OPEN,kernel)
    horizontal=cv2.dilate(horizontal,np.ones((7,1),np.uint8))
    projection=(horizontal[:,12:-12]>0).mean(axis=1)
    peaks=np.flatnonzero(projection>.5)
    groups=np.split(peaks,np.where(np.diff(peaks)>3)[0]+1)
    lines=np.array([float(np.average(g,weights=projection[g])) for g in groups if len(g)])
    vertical=cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((20,1),np.uint8))
    vertical=cv2.dilate(vertical,np.ones((1,13),np.uint8))
    best=None
    for start in lines[(lines>low)&(lines<high)]:
        # Three header rows have two internal separators; inverted grids have more.
        if len(lines[(lines>15)&(lines<start-12)])!=profile.header_separators:
            continue
        spacing=(799-start)/rows
        errors=np.array([np.min(abs(lines-(start+spacing*i)))/spacing for i in range(rows+1)])
        if (errors<.3).sum()<rows-1:
            continue
        body=(vertical[int(start+spacing):740,12:-12]>0).mean(axis=0)
        header=(vertical[10:int(start-8),12:-12]>0).mean(axis=0)
        separators=body>.45
        if separators.sum()<3*blocks:
            continue
        contrast=float(np.mean(body[separators]-header[separators]))
        if contrast<profile.header_contrast:
            continue
        candidate=(contrast-float(np.minimum(errors,.3).mean()),float(start/799))
        if best is None or candidate[0]>best[0]:
            best=candidate
    return best


def detect_rcf(image,profile=None):
    profile=profile or RCFProfile()
    if not isinstance(image,np.ndarray) or image.dtype!=np.uint8 or image.ndim!=3 or image.shape[2]!=3 or min(image.shape[:2])<35:
        raise ValueError('Expected a uint8 RGB page of at least 35 pixels per side.')
    # Working-resolution cap keeps batch processing practical, preserving source pixels.
    scale=min(1.,1800/max(image.shape[:2]))
    work=cv2.resize(image,None,fx=scale,fy=scale) if scale<1 else image
    mask=isolate_grid_lines(work,DetectionConfig())
    # Scanner frames can enclose both tables in one external contour. Remove
    # only the outer mask rim; source pixels remain available for every crop.
    rim_y=max(1,round(mask.shape[0]*.01))
    rim_x=max(1,round(mask.shape[1]*.01))
    mask[:rim_y,:]=0;mask[-rim_y:,:]=0
    mask[:,:rim_x]=0;mask[:,-rim_x:]=0
    contours,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    silhouette=np.zeros_like(mask)
    # A connected lattice still defines a table when its outer frame is broken.
    # Its hull encloses the intersections instead of requiring a closed border.
    for contour in contours:
        cv2.drawContours(silhouette,[cv2.convexHull(contour)],-1,255,cv2.FILLED)
    silhouette=cv2.morphologyEx(silhouette,cv2.MORPH_OPEN,np.ones((15,15),np.uint8))
    contours,_=cv2.findContours(silhouette,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    accepted=[]
    rejected=[]
    warnings=[]
    header_boxes=[]
    # Which way is up is decided from the whole page first (logo strip found anywhere along the top); the per-table
    # check below only runs when that is not clear.
    page_turn=None
    if profile.template is not None:
        found=page_orientation_scores(work,profile.template)
        if found:
            ranked=sorted(found,reverse=True)
            if ranked[0]>=profile.logo_threshold-.05 and ranked[0]-ranked[1]>=.12:
                page_turn=int(np.argmax(found))*90
            page_scores=found
    candidates = [(contour, None) for contour in contours]
    if profile.filled_header_cells:
        from .filled_headers import filled_header_tables
        candidates = [(np.rint(table).astype(np.int32)[:, None, :], table)
                      for table in filled_header_tables(work)] + candidates
    for contour, seed in candidates:
        area=cv2.contourArea(contour)
        if area<work.shape[0]*work.shape[1]*.025:
            continue
        # Rectangular fit tolerates pen spurs; orientation still requires actual signals.
        quad=seed if seed is not None else _ordered_quad(cv2.boxPoints(cv2.minAreaRect(contour)))
        if seed is None and any(old['header_verified'] and _table_overlap(quad, old['table'] * scale) > .75 for old in accepted):
            continue
        alternatives=[]
        for turn in range(1 if seed is not None else 4):
            table=np.roll(quad,-turn,axis=0).copy()
            width=np.linalg.norm(table[1]-table[0])
            height=np.linalg.norm(table[3]-table[0])
            if not profile.aspect[0]<width/height<profile.aspect[1]:
                continue
            table=_separate_move_grid(work,table,profile,relaxed=seed is not None)
            table=_trim_table_bottom(work,table,profile)
            raw=table
            table=_refine_table(work,table,threshold_offset=3 if seed is not None else 15)
            header=_rcf_header(work,table,profile)
            if header is None and seed is not None:
                header=_rcf_header(work,table,profile,threshold_offset=3)
            if header is None and table is not raw:
                # Straightening can lock onto a printed row line instead of the border; keep the plain box if that is what verifies.
                plain=_rcf_header(work,raw,profile)
                if plain is not None:
                    table,header=raw,plain
            logo=knight_score(work,table,profile)
            markers = seed is not None and (header is not None or len(_horizontal_lines(work, table, threshold_offset=3)) >= 10)
            if seed is not None and not markers:
                continue
            alternatives.append(dict(table=table,logo=logo,header=header,rotation=_clockwise_rotation(table),markers=markers))
        if not alternatives:
            if seed is None:
                header_boxes.append(quad/scale)   # not a table, but maybe the box of header fields above one
            continue   # not table-shaped in any turn (e.g. a header-fields box or a signature strip): not a missed sheet
        if page_turn is not None:
            # The page-level answer picks the turn; the table-relative score is kept only for reporting.
            for a in alternatives:
                if a['rotation']==page_turn:
                    a['logo']=max(a['logo'],page_scores[page_turn//90],profile.logo_threshold)
                else:
                    a['logo']=min(a['logo'],profile.logo_threshold-.1)
        logos=sorted([a for a in alternatives if a['logo']>=profile.logo_threshold],key=lambda a:-a['logo'])
        headers=sorted([a for a in alternatives if a['header']],key=lambda a:-a['header'][0])
        chosen=None
        signal=None
        marker_choices = [a for a in alternatives if a['markers']]
        if len(marker_choices) == 1:
            chosen = marker_choices[0]
            signal = 'three-filled-header-cells'
        elif logos and (len(logos)==1 or logos[0]['logo']-logos[1]['logo']>.08):
            chosen=logos[0]
            signal='knight-color-template'
            # The mark's orientation must also be one in which the header checks out. Forms that look alike turned 180 degrees
            # may verify both ways; then the mark decides. If none of the verified orientations is the mark's, it is a conflict.
            if headers and not any(np.max(abs(h['table']-chosen['table']))<=2 for h in headers):
                chosen=None  # conflicting signals must be reviewed, never guessed
        elif not logos and len(headers)==1:
            chosen=headers[0]
            signal='header-pattern-fallback'
        if chosen is None:
            bbox=np.array(cv2.boundingRect(contour))/scale
            rejected.append(dict(bbox=bbox.astype(int).tolist(),reason='Ambiguous or conflicting RCF orientation',
                logo_scores=[a['logo'] for a in alternatives]))
            continue
        table=chosen['table']/scale
        duplicates = [old for old in accepted if _table_overlap(table, old['table']) > .7]
        if duplicates:
            old = duplicates[0]
            if not old['header_verified'] and chosen['header'] is not None and _clockwise_rotation(table) == _clockwise_rotation(old['table']):
                old.update(table=table, header_verified=True, grid_start=chosen['header'][1])
            continue
        header=chosen['header']
        accepted.append(dict(table=table,contour=(contour/scale).astype(np.int32),
            logo=chosen['logo'],signal=signal,header_verified=header is not None,
            grid_start=header[1] if header else profile.move_start_fraction))
    # Physical source-page order, independent of the orientation correction.
    if accepted:
        tolerance=float(np.median([cv2.boundingRect(c['contour'])[3] for c in accepted]))*.15
        remaining=sorted(accepted,key=lambda c:cv2.boundingRect(c['contour'])[1])
        accepted=[]
        while remaining:
            row_y=cv2.boundingRect(remaining[0]['contour'])[1]
            row=[c for c in remaining if cv2.boundingRect(c['contour'])[1]<=row_y+tolerance]
            accepted.extend(sorted(row,key=lambda c:cv2.boundingRect(c['contour'])[0]))
            remaining=[c for c in remaining if cv2.boundingRect(c['contour'])[1]>row_y+tolerance]
    sheets=[]
    target=np.float32([[0,0],[profile.width-1,0],[profile.width-1,profile.height-1],[0,profile.height-1]])
    for index,c in enumerate(accepted,1):
        table=c['table']
        to_source=cv2.getPerspectiveTransform(UNIT,table)
        paper=cv2.perspectiveTransform(profile.paper_bounds[None],to_source)[0]
        envelope=cv2.perspectiveTransform(profile.envelope[None],to_source)[0]
        transform=cv2.getPerspectiveTransform(envelope,target)
        normalized=cv2.warpPerspective(image,transform,(profile.width,profile.height),
                                      borderValue=(255,255,255))
        angle=np.degrees(np.arctan2(table[1,1]-table[0,1],table[1,0]-table[0,0]))
        rotation=int(-round(float(angle)/90)*90)%360
        lo=np.floor(envelope.min(axis=0)).astype(int)
        hi=np.ceil(envelope.max(axis=0)).astype(int)+1
        clipped_lo=np.maximum(lo,[0,0]);clipped_hi=np.minimum(hi,[image.shape[1],image.shape[0]])
        x0,y0=map(int,clipped_lo);x1,y1=map(int,clipped_hi)
        crop=np.rot90(image[y0:y1,x0:x1],k=-(rotation//90)).copy()
        clipped=bool(np.any(lo<0) or np.any(hi>[image.shape[1],image.shape[0]]))
        sheet=DetectedSheet(index,c['contour'],table,envelope,transform,normalized,rotation,
                            c['logo'],crop,(x0,y0,x1,y1),profile.vertical_padding_pct)
        sheet.table_corners=table
        sheet.paper_corners=paper
        sheet.normalized_table=profile.normalized_table
        sheet.board_bbox=_board_cell_from_header_box(profile,header_boxes,transform,profile.board_bbox)
        if c['signal'] == 'three-filled-header-cells':
            from .filled_headers import board_cell_above_header, locate_board_cell
            # The Black band measured on this sheet places the TABLE NO. cell; the fixed boxes below are only fallbacks.
            sheet.board_bbox = (locate_board_cell(normalized) or
                                board_cell_above_header(normalized, profile.normalized_table, sheet.board_bbox))
        sheet.grid_start_fraction=c['grid_start']
        sheet.header_verified=c['header_verified']
        sheet.orientation_signal=c['signal']
        sheet.padding_clipped_by_source=clipped
        if clipped:
            warnings.append(f'Sheet {index}: requested padding reaches scan edge; source pixels preserved, normalization uses white beyond scan.')
        sheets.append(sheet)
    if not sheets:
        warnings.append('No confidently oriented RCF sheets; manual profile/region review required. Notch detector was not invoked.')
    if rejected:
        warnings.append(f'{len(rejected)} RCF candidate(s) require review.')
    full_mask=cv2.resize(mask,(image.shape[1],image.shape[0]),interpolation=cv2.INTER_NEAREST)
    return DetectionResult(sheets,full_mask,rejected,warnings)


def save_rcf_debug(image,result,directory,source,page,profile,*,save_natural=False):
    directory=Path(directory)
    directory.mkdir(parents=True,exist_ok=False)
    overlay=image.copy()
    records=[]
    for sheet in result.sheets:
        x0,y0,x1,y1=sheet.board_bbox
        board=np.float32([[x0,y0],[x1,y0],[x1,y1],[x0,y1]])
        board_source=cv2.perspectiveTransform(board[None],np.linalg.inv(sheet.transform))[0]
        regions=[(sheet.paper_corners,(0,200,0)),(sheet.table_corners,(0,80,255)),(board_source,(255,0,0))]
        if sheet.grid_start_fraction is not None:
            header=sheet.table_corners.copy()
            header[2]=header[1]+(sheet.table_corners[2]-header[1])*sheet.grid_start_fraction
            header[3]=header[0]+(sheet.table_corners[3]-header[0])*sheet.grid_start_fraction
            regions.append((header,(255,0,200)))
        for points,color in regions:
            cv2.polylines(overlay,[np.rint(points).astype(np.int32)],True,color,5)
        label=f'Sheet {sheet.sheet_index} / {sheet.rotation_clockwise} CW'
        pos=np.rint(sheet.table_corners.mean(axis=0)).astype(int)
        cv2.putText(overlay,label,tuple(pos),cv2.FONT_HERSHEY_SIMPLEX,1,(255,0,0),3)
        name=f'sheet_{sheet.sheet_index:03d}'
        if save_natural:
            _save_rgb(directory/(name+'.png'),sheet.crop)
        _save_rgb(directory/(name+'_normalized.png'),sheet.normalized)
        marked=sheet.normalized.copy()
        cv2.rectangle(marked,(x0,y0),(x1-1,y1-1),(255,0,0),3)
        cv2.polylines(marked,[np.rint(sheet.normalized_table).astype(np.int32)],True,(0,80,255),3)
        paper_normal=cv2.perspectiveTransform(sheet.paper_corners[None],sheet.transform)[0]
        cv2.polylines(marked,[paper_normal.astype(np.int32)],True,(0,200,0),3)
        if sheet.grid_start_fraction is not None:
            top=sheet.normalized_table.copy()
            top[2]=top[1]+(sheet.normalized_table[2]-top[1])*sheet.grid_start_fraction
            top[3]=top[0]+(sheet.normalized_table[3]-top[0])*sheet.grid_start_fraction
            cv2.polylines(marked,[top.astype(np.int32)],True,(255,0,200),3)
        if not sheet.header_verified:
            cv2.putText(marked,'Pink: reference header; row pattern uncertain',(45,45),
                        cv2.FONT_HERSHEY_SIMPLEX,.6,(180,0,140),2)
        _save_rgb(directory/(name+'_overlay.png'),marked)
        _save_rgb(directory/(name+'_board.png'),sheet.normalized[y0:y1,x0:x1])
        records.append(dict(index=sheet.sheet_index,sheet_index=sheet.sheet_index,
            source_corners=sheet.source_corners.tolist(),rotation_clockwise=sheet.rotation_clockwise,
            signal=sheet.orientation_signal,logo_score=sheet.geometry_score,board_bbox=sheet.board_bbox,
            table_corners=sheet.table_corners.tolist(),paper_corners=sheet.paper_corners.tolist(),
            transform=sheet.transform.tolist(),crop_bbox=list(sheet.crop_bbox),
            grid_start_fraction=sheet.grid_start_fraction,header_verified=sheet.header_verified,
            padding_clipped=sheet.padding_clipped_by_source))
    preview_scale=min(1.,1600/max(overlay.shape[:2]))
    preview=cv2.resize(overlay,None,fx=preview_scale,fy=preview_scale)
    _save_rgb(directory/'overlay.png',preview)
    cv2.imwrite(str(directory/'lines.png'),cv2.resize(result.line_mask,None,fx=preview_scale,fy=preview_scale,interpolation=cv2.INTER_NEAREST))
    report=dict(profile='rcf',source=str(source),page=page,sheets=records,rejected=result.rejected,
                warnings=result.warnings,padding_vertical_pct=profile.vertical_padding_pct,
                padding_horizontal_pct=profile.horizontal_padding_pct,
                paper_boundary='Reference-calibrated envelope inferred from table, not a measured paper edge')
    (directory/'detections.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf',nargs='+',type=Path)
    parser.add_argument('--debug',type=Path,required=True)
    parser.add_argument('--dpi',type=int,default=150)
    parser.add_argument('--vertical-padding-pct',type=float,default=9)
    parser.add_argument('--horizontal-padding-pct',type=float,default=3)
    parser.add_argument('--natural-crops',action='store_true',help='Also save lossless source-resolution crops; requires substantial disk space')
    args=parser.parse_args()
    args.debug.mkdir(parents=True,exist_ok=False)
    profile=RCFProfile(vertical_padding_pct=args.vertical_padding_pct,
                       horizontal_padding_pct=args.horizontal_padding_pct)
    reports=[]
    for source in args.pdf:
        for page in render_pdf(source,dpi=args.dpi):
            result=detect_rcf(page.image,profile)
            report=save_rcf_debug(page.image,result,args.debug/source.stem/f'page_{page.page_number:04d}',source,page.page_number,profile,save_natural=args.natural_crops)
            reports.append(report)
            print(f'{source.name} page {page.page_number}: {len(result.sheets)} sheets / {len(result.rejected)} rejected',flush=True)
    (args.debug/'summary.json').write_text(json.dumps(reports,indent=2),encoding='utf-8')

if __name__=='__main__':
    main()
