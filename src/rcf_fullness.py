"""RCF 3 x 20 move-grid calibration and conservative ink suggestions."""
from dataclasses import asdict, dataclass
import cv2
import numpy as np
from .fullness import NEARLY_EMPTY_MAX_MOVE
from .presets.models import GridSpec

DEFAULT_GRID = GridSpec()  # 3 blocks x 20 rows = 60 moves (the rcf-60 preset)
RCF_MEASUREMENT_VERSION = 1
BLOCK_WIDTH, ROW_HEIGHT = 300, 50  # aligned pixels per block / per row


@dataclass(frozen=True)
class RCFFullnessConfig:
    density_threshold: float = .018
    minimum_focus: float = 25.0
    tail_support: int = 2

    def __post_init__(self):
        if not 0 < self.density_threshold < 1 or not np.isfinite(self.minimum_focus) or self.minimum_focus < 0:
            raise ValueError('Invalid RCF density or focus threshold.')
        if type(self.tail_support) is not int or not 1 <= self.tail_support <= 3:
            raise ValueError('Require support in one to three final rows.')


def measure_first_move(aligned, *, trustworthy=True):
    """Closed-set 1/61 evidence from printed glyph geometry, without OCR."""
    result = dict(value=None, status='uncertain', method='printed-number-components', components=[])
    if not trustworthy:
        return result
    gray = cv2.cvtColor(aligned[:50,:45], cv2.COLOR_RGB2GRAY)
    ink = (gray < 170).astype(np.uint8)*255
    lines = (cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((1,28),np.uint8)) |
             cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((38,1),np.uint8)))
    ink[cv2.dilate(lines,np.ones((3,3),np.uint8))>0] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink,8)
    glyphs = sorted([v.tolist() for v in stats[1:]
        if v[4]>=12 and 10<=v[3]<=37 and 2<=v[2]<=23 and v[0]>2 and v[0]+v[2]<42
        and v[1]>2 and v[1]+v[3]<48], key=lambda v:v[0])
    result['components'] = glyphs
    result['ink_pixels'] = sum(g[4] for g in glyphs)
    if len(glyphs)==1 and glyphs[0][2]/glyphs[0][3] < .48:
        result.update(value=1,status='measured')
    elif len(glyphs)==2:
        left,right = glyphs
        # A broad curved leading digit plus a narrow trailing 1, aligned in one row.
        if (.48<=left[2]/left[3]<=.8 and right[2]/right[3]<.48 and
            2<=right[0]-left[0]-left[2]<=10 and abs(left[1]-right[1])<=6 and
            abs(left[3]-right[3])<=6 and left[4]>=right[4]*1.4):
            result.update(value=61,status='measured')
    return result


def confident_continuation(evidence):
    """Unknown or measured 1 never constrains the board grouping."""
    return (evidence.get('value') == 61 and
            (evidence.get('status') == 'manual' or
             (evidence.get('status') == 'measured' and len(evidence.get('components', [])) == 2)))


def measure_rcf_rows(rgb, normalized_table, grid_start_fraction, *, header_verified=True, config=None, grid_spec=None, _retry_geometry=True):
    config = config or RCFFullnessConfig()
    spec = grid_spec or DEFAULT_GRID
    blocks, rows = spec.blocks, spec.rows
    total = spec.total_moves
    width, height = BLOCK_WIDTH * blocks, ROW_HEIGHT * rows
    if rgb.shape != (1400,1000,3) or rgb.dtype != np.uint8:
        raise ValueError('Expected a 1000 x 1400 uint8 RGB normalized sheet.')
    table = np.asarray(normalized_table, np.float32)
    if table.shape != (4,2) or not np.isfinite(table).all() or not .02 < grid_start_fraction < .45:
        raise ValueError('Invalid RCF table calibration.')
    grid = table.copy()
    grid[0] += (table[3]-table[0])*grid_start_fraction
    grid[1] += (table[2]-table[1])*grid_start_fraction
    transform = cv2.getPerspectiveTransform(grid, np.float32([[0,0],[width-1,0],[width-1,height-1],[0,height-1]]))
    aligned = cv2.warpPerspective(rgb, transform, (width,height), borderValue=(255,255,255))
    gray = cv2.cvtColor(aligned, cv2.COLOR_RGB2GRAY)
    focus = float(cv2.Laplacian(gray,cv2.CV_64F).var())
    result = dict(format='rcf', analysis_version=RCF_MEASUREMENT_VERSION, status='grid_uncertain', low_quality=False,
                  focus_variance=round(focus,3), density_threshold=config.density_threshold, configuration=asdict(config),
                  rows=[], filled_moves=[], looks_full=False, looks_nearly_empty=False,
                  total_moves=total,
                  calibration=dict(groups=blocks, rows_per_group=rows, aligned_size=[width,height],
                                   number_gutter=38, row_margin=6), reasons=[])
    result['first_move'] = dict(value=None, status='not_used')
    # Header typography is irrelevant to move measurements. Validate the actual
    # move-row anchors below even when the header pattern was not recognized.
    ink = cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,41,12)
    ink[gray>225] = 0
    horizontal = np.zeros_like(ink)
    for angle in (-3,-1.5,0,1.5,3):
        rise = round(np.tan(np.deg2rad(angle))*89)
        kernel = np.zeros((abs(rise)+1,90),np.uint8)
        cv2.line(kernel,(0,max(0,-rise)),(89,max(0,rise)),1,1)
        horizontal |= cv2.morphologyEx(ink,cv2.MORPH_OPEN,kernel)
    projection = (horizontal[:,10:-10]>0).mean(axis=1)
    strengths = [float(projection[max(0,round(y)-7):min(height,round(y)+8)].max()) for y in np.linspace(0,height-1,rows+1)]
    result['anchor_strengths'] = strengths
    if sum(s>.35 for s in strengths)<rows-1:
        if _retry_geometry:
            from .rcf_detection import _refine_table
            refined = _refine_table(rgb, table)
            if np.max(np.abs(refined-table)) > 2:
                retry = measure_rcf_rows(rgb, refined, grid_start_fraction, config=config, grid_spec=spec, _retry_geometry=False)
                if retry['status'] == 'measured':
                    retry['calibration']['refined_table'] = refined.tolist()
                    return retry
        result['reasons'] = ['Move-row grid uncertain']
        return result
    if focus<config.minimum_focus:
        result['low_quality']=True
        result['reasons']=['Move-grid image too soft']
        return result
    # This tiny existing 45x50 gutter check adds no page rendering or OCR pass.
    evidence = measure_first_move(aligned)
    if confident_continuation(evidence):
        result['first_move'] = evidence
    vertical = np.zeros_like(ink)
    for angle in (-3,-2,-1,0,1,2,3):
        rise=round(np.tan(np.deg2rad(angle))*99)
        kernel=np.zeros((100,abs(rise)+1),np.uint8)
        cv2.line(kernel,(max(0,-rise),0),(max(0,rise),99),1,1)
        vertical |= cv2.morphologyEx(ink,cv2.MORPH_OPEN,kernel)
    # Long straight separators remain identifiable through handwriting and
    # broken scan pixels, even when a vertical opening misses their slope.
    segments = cv2.HoughLinesP(ink, 1, np.pi/720, 100, minLineLength=250, maxLineGap=25)
    if segments is not None:
        for x0,y0,x1,y1 in segments[:,0]:
            if abs(y1-y0)>300 and abs(x1-x0)<abs(y1-y0)*.12:
                cv2.line(vertical,(x0,y0),(x1,y1),255,5)
    lines = cv2.dilate(horizontal|vertical,np.ones((3,3),np.uint8))
    writing = cv2.bitwise_and(ink,cv2.bitwise_not(lines))
    count,labels,stats,_ = cv2.connectedComponentsWithStats(writing,8)
    keep = np.zeros(count,np.uint8)
    for i in range(1,count):
        if stats[i,cv2.CC_STAT_AREA]>=8 and stats[i,cv2.CC_STAT_HEIGHT]>=3:
            keep[i]=1
    writing = keep[labels]
    inverse = np.linalg.inv(transform)
    for group in range(blocks):
        for index in range(rows):
            x0,x1 = group*BLOCK_WIDTH+38, (group+1)*BLOCK_WIDTH-8
            # Use the local row lines in each move column rather than assuming
            # residual perspective gives all three columns identical row edges.
            local = (horizontal[:, group*BLOCK_WIDTH+10:(group+1)*BLOCK_WIDTH-10]>0).mean(axis=1)
            edges=[]
            for expected in (index*ROW_HEIGHT, (index+1)*ROW_HEIGHT):
                lo,hi=max(0,expected-14),min(height,expected+15)
                peak=lo+int(np.argmax(local[lo:hi]))
                edges.append(peak if local[peak]>.25 else min(height-1,expected))
            y0,y1 = edges[0]+6, edges[1]-6
            density = float(writing[y0:y1,x0:x1].mean())
            move = group*rows+index+1
            filled = density>=config.density_threshold
            points = cv2.perspectiveTransform(np.float32([[[x0,y0],[x1,y0],[x1,y1],[x0,y1]]]),inverse)[0]
            lo,hi = points.min(axis=0),points.max(axis=0)
            bbox=[max(0,int(np.floor(lo[0]))),max(0,int(np.floor(lo[1]))),min(1000,int(np.ceil(hi[0]))),min(1400,int(np.ceil(hi[1])))]
            result['rows'].append(dict(move=move,bbox=bbox,density=round(density,6),filled=filled))
            if filled: result['filled_moves'].append(move)
    result['status']='measured'
    result['looks_full']=len(result['filled_moves']) == total
    result['missing_moves']=[move for move in range(1,total+1) if move not in result['filled_moves']]
    result['measurement_version']=2
    result['looks_nearly_empty']=all(move<=NEARLY_EMPTY_MAX_MOVE for move in result['filled_moves'])
    return result
