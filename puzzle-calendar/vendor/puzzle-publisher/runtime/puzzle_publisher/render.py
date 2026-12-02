"""Vector-only Chinese paper rendering with measured, fail-closed geometry.

Coordinates in the returned evidence use millimetres from the page's top left.
This module never solves production puzzles, changes clues, or rates difficulty.
Student drawing only reads the public puzzle projection; solutions enter solely
through the explicit, separately checked ``answers`` argument.
"""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
import os
from pathlib import Path
import re

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from puzzle_engine.api import ADAPTERS
from puzzle_engine.common import stable_hash

MM = 72 / 25.4
PAPERS = {'A4': (210.0, 297.0), 'A5': (148.0, 210.0), 'Letter': (215.9, 279.4)}
NAMES = {'sudoku': '数独', 'nonogram': '数织', 'maze': '迷宫'}
THEMES = {'minimal', 'newspaper', 'notebook', 'cute', 'chinese', 'modern'}
RULES = {
    'sudoku': ['在每个空格填入一个数字。四阶使用 1 至 4，九阶使用 1 至 9。',
               '每一行、每一列、每一个粗线宫内，数字都不能重复。',
               '四阶每宫为 2×2 格，九阶每宫为 3×3 格。小字候选可记在空格里。'],
    'nonogram': ['按左侧与上方的数字涂黑方格；数字依次表示连续黑格的长度。',
                 '同行或同列的相邻黑格段之间，至少留一个白格。',
                 '行线索从左到右读，列线索从上到下读。线索 0 表示整行或整列留白。',
                 '可用小叉标记确定留白的格子；小叉是笔记，不是线索。'],
    'maze': ['从标注“入口”的外墙缺口进入，沿通道画线，到标注“出口”的缺口离开。',
             '只能上下左右通行，不能穿过墙线，也不能斜穿墙角。',
             '无需走遍所有格子。入口为空心圆，出口为双圆，文字与开口同时保留。'],
}
SHORT_RULES = {
    'sudoku': '每行、每列、每宫的数字均不重复。可在空格内记候选数。',
    'nonogram': '依次按数字涂黑；黑格段之间至少留一白格。0 表示全白。',
    'maze': '从入口沿通道到出口，不穿墙，不斜走；无需走遍所有格。',
}


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _font(path):
    chosen = path or os.environ.get('PUZZLE_PUBLISHER_FONT') or '/System/Library/Fonts/Supplemental/Arial Unicode.ttf'
    chosen = Path(chosen).expanduser().resolve()
    if not chosen.is_file():
        raise ValueError('未找到中文字体；请通过 font_path 或 PUZZLE_PUBLISHER_FONT 指定可嵌入的 Unicode 字体。')
    digest = sha256(chosen.read_bytes()).hexdigest()
    name = 'PuzzlePublisher_' + digest[:16]
    try:
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(chosen)))
    except Exception as exc:
        raise ValueError(f'无法嵌入指定字体：{chosen.name}') from exc
    return name, chosen, digest


class _Page:
    def __init__(self, canvas, font, width, height, safe, role, number):
        self.c, self.font, self.width, self.height = canvas, font, width, height
        self.safe = safe
        self.boxes = []
        self.texts = []
        self.record = {'page_number': number, 'role': role, 'width_mm': width, 'height_mm': height,
                       'safe_bbox_mm': safe, 'measured_text': self.texts, 'geometry': None}

    def bounds(self, box):
        if any(not _finite(x) for x in box) or box[0] > box[2] or box[1] > box[3]:
            raise ValueError('无效绘图坐标。')
        if any((box[0] < self.safe[0] - 0.001, box[1] < self.safe[1] - 0.001,
                box[2] > self.safe[2] + 0.001, box[3] > self.safe[3] + 0.001)):
            raise ValueError(f'版面空间不足：第 {self.record["page_number"]} 页的内容超出安全区域。')
        self.boxes.append(box)

    def glyphs(self, text):
        if not isinstance(text, str):
            raise ValueError('文字必须是字符串。')
        face = pdfmetrics.getFont(self.font).face
        missing = sorted({ord(c) for c in text if c not in '\n' and not face.charToGlyph.get(ord(c))})
        if missing:
            raise ValueError('字体缺少字形 glyph：' + ', '.join(f'U+{n:04X}' for n in missing))

    def text(self, text, x, top, size, *, role='text', align='left', bold=False):
        self.glyphs(text)
        advance = pdfmetrics.stringWidth(text, self.font, size) / MM
        ascent, descent = pdfmetrics.getAscentDescent(self.font, size)
        if align == 'center':
            x -= advance / 2
        elif align == 'right':
            x -= advance
        pad = .10 / MM if bold else 0
        height = (ascent - descent) / MM
        bbox = [x-pad, top-pad, x+advance+pad, top+height+pad]
        self.bounds(bbox)
        self.c.saveState()
        self.c.setFillColor(colors.black)
        self.c.setStrokeColor(colors.black)
        textobj = self.c.beginText(x*MM, (self.height-top)*MM-ascent)
        textobj.setFont(self.font, size)
        if bold:
            self.c.setLineWidth(.20)
            textobj.setTextRenderMode(2)
        textobj.textOut(text)
        self.c.drawText(textobj)
        self.c.restoreState()
        self.texts.append({'text': text, 'role': role, 'font_pt': size, 'bbox_mm': bbox, 'bold': bold})
        return height

    def wrap(self, text, x, top, width, size, *, role='text', gap_mm=1.2):
        self.glyphs(text)
        if width <= 0:
            raise ValueError('文字排版空间不足。')
        line = ''
        lines = []
        for char in text:
            if char == '\n':
                lines.append(line)
                line = ''
            elif pdfmetrics.stringWidth(line+char, self.font, size) / MM > width:
                if not line:
                    raise ValueError('文字尺寸大于可用空间。')
                if char in '，。；：！？、）】》〉」』”’％%' and len(line)>2:
                    # Keep closing punctuation with preceding text instead of
                    # producing a line containing only a Chinese full stop.
                    lines.append(line[:-2])
                    line=line[-2:]+char
                elif line[-1] in '（【《〈「『“‘' and len(line)>1:
                    lines.append(line[:-1])
                    line=line[-1]+char
                else:
                    lines.append(line)
                    line = char
            else:
                line += char
        if line:
            lines.append(line)
        for line in lines:
            if line:
                height = self.text(line, x, top, size, role=role)
            else:
                ascent, descent = pdfmetrics.getAscentDescent(self.font, size)
                height = (ascent-descent)/MM
            top += height + gap_mm
        return top

    def line(self, x1, y1, x2, y2, weight=.6, color=None):
        pad = weight/(2*MM)
        self.bounds([min(x1,x2)-pad,min(y1,y2)-pad,max(x1,x2)+pad,max(y1,y2)+pad])
        self.c.setLineWidth(weight)
        self.c.setStrokeColor(color or colors.black)
        self.c.line(x1*MM,(self.height-y1)*MM,x2*MM,(self.height-y2)*MM)

    def rect(self, x, y, width, height, weight=.6, fill=False, color=None):
        pad = weight/(2*MM)
        self.bounds([x-pad,y-pad,x+width+pad,y+height+pad])
        self.c.setLineWidth(weight)
        self.c.setStrokeColor(color or colors.black)
        self.c.setFillColor(color or colors.black)
        self.c.rect(x*MM,(self.height-y-height)*MM,width*MM,height*MM,stroke=1,fill=int(fill))

    def circle(self,x,y,radius,weight=.6):
        pad=weight/(2*MM)
        self.bounds([x-radius-pad,y-radius-pad,x+radius+pad,y+radius+pad])
        self.c.setStrokeColor(colors.black)
        self.c.setLineWidth(weight)
        self.c.circle(x*MM,(self.height-y)*MM,radius*MM,stroke=1,fill=0)

    def finish(self):
        self.record['content_bbox_mm'] = [min(b[0] for b in self.boxes), min(b[1] for b in self.boxes),
                                           max(b[2] for b in self.boxes), max(b[3] for b in self.boxes)]
        self.record['drawing_objects'] = []
        for item in self.texts:
            x1,y1,x2,y2=item['bbox_mm']
            drawing={'kind':'text','role':item['role'],'x_mm':x1,'y_mm':self.height-y2,
                     'width_mm':x2-x1,'height_mm':y2-y1,'font_pt':item['font_pt']}
            if item['role']!='answer_digit':
                drawing['text']=item['text']
            else:
                # Answer content is delivered solely in the separate answer PDF.
                # Geometry logs retain no newly completed digit values.
                item.pop('text',None)
            self.record['drawing_objects'].append(drawing)
        self.c.showPage()
        return self.record


def _config(spec):
    try:
        p=spec['print']; theme=spec['theme']['id']; product=spec['product']
        width,height=PAPERS[p['paper']]
        large=spec.get('audience')=='large_print' or spec['layout']['template_id']=='large_print'
        if p.get('orientation')!='portrait' or p['profile'] not in {'home_bw','home_color'}:
            raise ValueError('仅支持家用黑白或彩色、竖向页面。')
        if theme not in THEMES or p['duplex'] not in {'simplex','long_edge','short_edge'}:
            raise ValueError('不支持的主题或翻页方向。')
        if not _finite(p['margin_mm']) or not 12 <= p['margin_mm'] <= 30 or not _finite(p['binding_gutter_mm']) or not 0 <= p['binding_gutter_mm'] <= 10:
            raise ValueError('页边距或装订留白尺寸无效。')
        if product.get('kind') not in {'sheet','book'} or not isinstance(product.get('title'),str) or not 1 <= len(product['title']) <= 80 or type(product.get('include_cover')) is not bool:
            raise ValueError('产品配置无效。')
        return p,theme,width,height,large
    except (KeyError,TypeError) as exc:
        raise ValueError('缺少有效的排版配置字段。') from exc


def _safe(print_spec,width,height,number):
    margin,gutter=print_spec['margin_mm'],print_spec['binding_gutter_mm']
    left=top=right=bottom=margin
    if print_spec['duplex']=='short_edge':
        if number%2: top+=gutter
        else: bottom+=gutter
    elif print_spec['duplex']=='long_edge' and number%2==0:
        right+=gutter
    else:
        left+=gutter
    return [left,top,width-right,height-bottom]


def _decoration(page,theme,profile):
    left,top,right,_=page.safe
    color=colors.HexColor({'minimal':'#263F45','newspaper':'#252525','notebook':'#254E78',
                          'cute':'#7D3158','chinese':'#8A2626','modern':'#174A64'}[theme]) if profile=='home_color' else colors.black
    y=top+14.5
    if theme=='newspaper':
        page.line(left+.3,y,right-.3,y,1.2,color)
        page.line(left+.3,y+1,right-.3,y+1,.5,color)
    elif theme=='notebook':
        for offset in (0,1.6): page.line(left+.3,y+offset,right-.3,y+offset,.5,color)
    elif theme=='cute':
        page.circle(right-3,top+4,2,.8)
        page.circle(right-8,top+4,1,.6)
        page.line(left+.3,y,right-.3,y,.6,color)
    elif theme=='chinese':
        page.rect(right-8,top+1,7,7,1,color=color)
        page.line(left+.3,y,right-.3,y,.8,color)
    elif theme=='modern':
        page.rect(left+.3,y-1,10,1.5,.5,fill=True,color=color)
        page.line(left+13,y,right-.3,y,.6,color)
    else:
        page.line(left+.3,y,right-.3,y,.6,color)


def _footer(page):
    left,_,right,bottom=page.safe
    page.text(f'{page.record["page_number"]}',(left+right)/2,bottom-4.2,9,role='page_number',align='center')


def _center_number(page,text,cx,cy,size,role,bold=False):
    ascent,descent=pdfmetrics.getAscentDescent(page.font,size)
    page.text(str(text),cx,cy-(ascent-descent)/MM/2,size,role=role,align='center',bold=bold)


def _geometry(page,puzzle,top,bottom,large):
    name=puzzle['type_id']; params=puzzle['params']; n=params.get('size',params.get('rows'))
    left,_,right,_=page.safe; available_width=right-left; available_height=bottom-top
    outer=8 if name=='maze' else 3
    size=16 if large else 12
    line_pt=.8 if large else .6
    thick=1.6 if large else 1.2
    left_band=top_band=0
    clue_rows=0
    if name=='nonogram':
        row_texts=['  '.join(map(str,row)) if row else '0' for row in puzzle['clues']['row_runs']]
        left_band=max(pdfmetrics.stringWidth(text,page.font,size)/MM for text in row_texts)+4
        clue_rows=max(max(map(len,puzzle['clues']['col_runs'])),1)
        top_band=clue_rows*size*1.2/MM+2
    if name=='maze':
        wall=thick/MM
        minimum=(6 if large else 4)+wall
        preferred=6+wall
        pitch=min(preferred,(available_width-2*outer-wall)/n,(available_height-2*outer-wall)/n)
        if pitch+1e-7<minimum:
            raise ValueError('版面空间不足：迷宫净通道尺寸低于下限，请增大纸张或减少留白。')
        board_width=board_height=n*pitch+wall
    else:
        minimum=(10 if large else (9 if name=='sudoku' else 7))
        preferred=(12 if name=='sudoku' else 11) if large else 9
        stroke=thick/MM
        pitch=min(preferred,(available_width-2*outer-left_band-stroke)/n,(available_height-2*outer-top_band-stroke)/n)
        if pitch+1e-7<minimum:
            raise ValueError('版面空间不足：格宽或线索无法满足最小尺寸，请增大纸张或减少留白。')
        board_width=board_height=n*pitch
    total_width=board_width+left_band+2*outer
    total_height=board_height+top_band+2*outer
    total_x=left+(available_width-total_width)/2
    total_y=top+(available_height-total_height)/2
    x=total_x+outer+left_band
    y=total_y+outer+top_band
    geometry={'type_id':name,'rows':n,'cols':n,'cell_mm':pitch,'cell_pitch_mm':pitch,'minimum_cell_mm':minimum,
              'board_bbox_mm':[x,page.height-y-board_height,board_width,board_height],
              'board_top_left_bbox_mm':[x,y,x+board_width,y+board_height],
              'grid_origin_mm':[x+(thick/(2*MM) if name=='maze' else 0),
                                page.height-y-board_height+(thick/(2*MM) if name=='maze' else 0)],
              'clue_font_pt':size,'grid_stroke_pt':line_pt,
              'component_bbox_mm':[total_x,total_y,total_x+total_width,total_y+total_height],
              'outer_pad_mm':outer,'left_clue_band_mm':left_band,'top_clue_band_mm':top_band,
              'column_clue_rows':clue_rows,'font_pt':size,'grid_pt':line_pt,'region_pt':thick}
    if name=='maze':
        geometry.update(wall_pt=thick,clear_corridor_mm=pitch-thick/MM,minimum_clear_corridor_mm=6 if large else 4,outer_openings=2)
    return geometry


def _grid(page,puzzle,g,solution):
    name=puzzle['type_id']; n=g['rows']; pitch=g['cell_mm']; x,y,_,_=g['board_top_left_bbox_mm']
    if name=='nonogram' and solution is not None:
        # Inset black cells preserve a visible grid at every edge.
        for row in range(n):
            for col in range(n):
                if solution[row][col]:
                    page.rect(x+col*pitch+.3,y+row*pitch+.3,pitch-.6,pitch-.6,.5,fill=True)
    for i in range(n+1):
        group=puzzle['params']['box_rows'] if name=='sudoku' else 5
        weight=g['region_pt'] if i%group==0 or i==n else g['grid_pt']
        page.line(x+i*pitch,y,x+i*pitch,y+n*pitch,weight)
        page.line(x,y+i*pitch,x+n*pitch,y+i*pitch,weight)
    if name=='sudoku':
        board=puzzle['clues'] if solution is None else solution
        for row in range(n):
            for col in range(n):
                if board[row][col]:
                    given=bool(puzzle['clues'][row][col])
                    _center_number(page,board[row][col],x+(col+.5)*pitch,y+(row+.5)*pitch,g['font_pt'],
                                   'given' if given else 'answer_digit',bold=given and solution is not None)
    else:
        font_pt=g['font_pt']; lineheight=font_pt*1.2/MM
        for row,runs in enumerate(puzzle['clues']['row_runs']):
            text='  '.join(map(str,runs)) if runs else '0'
            ascent,descent=pdfmetrics.getAscentDescent(page.font,font_pt)
            page.text(text,x-2,y+(row+.5)*pitch-(ascent-descent)/MM/2,font_pt,role='row_clue',align='right')
        for col,runs in enumerate(puzzle['clues']['col_runs']):
            runs=runs or [0]
            for i,value in enumerate(runs):
                ascent,descent=pdfmetrics.getAscentDescent(page.font,font_pt)
                textheight=(ascent-descent)/MM
                texttop=y-2-(len(runs)-i-1)*lineheight-textheight
                page.text(str(value),x+(col+.5)*pitch,texttop,font_pt,role='column_clue',align='center')


def _maze(page,puzzle,g,solution,large):
    n=g['rows']; pitch=g['cell_mm']; wall=g['wall_pt']; half=wall/(2*MM)
    x,y,_,_=g['board_top_left_bbox_mm']; x+=half; y+=half
    passages={tuple(sorted((tuple(edge['from']),tuple(edge['to'])))) for edge in puzzle['clues']['passages']}
    opening={(tuple(puzzle['clues'][key]['cell']),puzzle['clues'][key]['outside_edge']) for key in ('entrance','exit')}
    for row in range(n):
        for col in range(n):
            cell=(row,col)
            if row==0 and (cell,'north') not in opening:
                page.line(x+col*pitch,y,x+(col+1)*pitch,y,wall)
            if col==0 and (cell,'west') not in opening:
                page.line(x,y+row*pitch,x,y+(row+1)*pitch,wall)
            if row==n-1:
                if (cell,'south') not in opening: page.line(x+col*pitch,y+n*pitch,x+(col+1)*pitch,y+n*pitch,wall)
            elif (cell,(row+1,col)) not in passages:
                page.line(x+col*pitch,y+(row+1)*pitch,x+(col+1)*pitch,y+(row+1)*pitch,wall)
            if col==n-1:
                if (cell,'east') not in opening: page.line(x+n*pitch,y+row*pitch,x+n*pitch,y+(row+1)*pitch,wall)
            elif (cell,(row,col+1)) not in passages:
                page.line(x+(col+1)*pitch,y+row*pitch,x+(col+1)*pitch,y+(row+1)*pitch,wall)
    for key,label in [('entrance','入口'),('exit','出口')]:
        port=puzzle['clues'][key]; row,col=port['cell']; edge=port['outside_edge']
        cx=x+(col+.5)*pitch; cy=y+(row+.5)*pitch
        page.circle(cx,cy,.65,.6)
        if key=='exit': page.circle(cx,cy,1.0,.6)
        label_size=14 if large else 11
        ascent,descent=pdfmetrics.getAscentDescent(page.font,label_size)
        textheight=(ascent-descent)/MM
        if edge=='north': page.text(label,cx,y-2-textheight,label_size,role=key,align='center')
        elif edge=='south': page.text(label,cx,y+n*pitch+2,label_size,role=key,align='center')
        else:
            # Stacked Chinese keeps the side annotation within its 8 mm band.
            for i,char in enumerate(label):
                lx=x-2 if edge=='west' else x+n*pitch+2
                page.text(char,lx,cy-textheight+(i*textheight),label_size,role=key,align='right' if edge=='west' else 'left')
    entrance_boxes=[t['bbox_mm'] for t in page.texts if t['role']=='entrance']
    exit_boxes=[t['bbox_mm'] for t in page.texts if t['role']=='exit']
    # Both openings may legally be adjacent on the same outside edge. Their
    # Chinese labels are wider than a recommended 6 mm corridor, so checking
    # only the page edge does not establish a readable layout. Fail before
    # publishing rather than silently change an opening or shrink the font.
    for a in entrance_boxes:
        for b in exit_boxes:
            if min(a[2],b[2])+1>max(a[0],b[0]) and min(a[3],b[3])+1>max(a[1],b[1]):
                raise ValueError('入口与出口标注空间不足，标注重叠或间隔小于 1 毫米；当前题面不能安全排版。')
    if solution is not None:
        for (r1,c1),(r2,c2) in zip(solution,solution[1:]):
            page.line(x+(c1+.5)*pitch,y+(r1+.5)*pitch,x+(c2+.5)*pitch,y+(r2+.5)*pitch,1.2)


def _example(page,name,y,large):
    """Independent tutorial fragments; no production puzzle or answer is read."""
    left,_,right,_=page.safe; size=14 if large else 11
    if name=='sudoku':
        known=[1,2,3]; missing=4
        if set(known+[missing]) != set(range(1,5)): raise ValueError('规则示例验证失败。')
        return page.wrap('独立小例：四阶数独某行已有 1、2、3，最后一格应填 4；仍需同时检查该列与该宫。',left,y,right-left,size,role='tutorial')
    if name=='nonogram':
        cells=[1,1,0,1,0]
        if ADAPTERS['nonogram']._runs(cells)!=[2,1]: raise ValueError('规则示例验证失败。')
        y=page.wrap('独立小例：线索 2 1 表示两段黑格，长度分别为 2 和 1。下图中间留有白格。',left,y,right-left,size,role='tutorial')+3
        for index,value in enumerate(cells): page.rect(left+.3+index*9,y,9,9,.6,fill=bool(value))
        return y+13
    path=[(0,0),(0,1),(1,1)]
    if not all(abs(a[0]-b[0])+abs(a[1]-b[1])==1 for a,b in zip(path,path[1:])): raise ValueError('规则示例验证失败。')
    return page.wrap('独立小例：先向右走一格，再向下走一格，是两步通行；不能从起点斜连到终点。每一步都要确认中间没有墙。',left,y,right-left,size,role='tutorial')


def render_pdf(spec: dict, puzzles: list[dict], destination: Path, *, answers: list[dict]|None=None,
               font_path: Path|None=None) -> dict:
    """Write a checked vector PDF, returning physical and semantic evidence.

    Geometry is parity-aligned between student/answer files by retaining the same
    optional cover and independent rule sheets. Files stay upright; short-edge
    duplex means top/bottom binding margins, not a hidden PDF page rotation.
    Nothing is written to ``destination`` until all pages and font embedding pass.
    """
    p,theme,width,height,large=_config(spec)
    if not isinstance(puzzles,list) or not 1<=len(puzzles)<=50:
        raise ValueError('谜题数量必须为 1 至 50。')
    if spec['product']['kind']=='sheet' and (len(puzzles)!=1 or spec['product']['include_cover']):
        raise ValueError('单页产品必须恰有一道题，且不能附加封面。')
    public=[]; ids=set()
    for candidate in puzzles:
        if not isinstance(candidate,dict): raise ValueError('谜题必须为对象。')
        item={key:candidate.get(key) for key in ('puzzle_id','type_id','ruleset_version','params','clues')}
        if not isinstance(item['puzzle_id'],str) or not re.fullmatch(r'P[0-9]{4}',item['puzzle_id']) or item['puzzle_id'] in ids:
            raise ValueError('题号必须唯一且符合 P0001 格式。')
        ids.add(item['puzzle_id'])
        adapter=ADAPTERS.get(item['type_id']) if isinstance(item['type_id'],str) else None
        errors=adapter.validate_input(item) if adapter else ['unsupported type_id']
        if errors: raise ValueError('无效题目：'+'; '.join(errors))
        difficulty=candidate.get('difficulty')
        item['difficulty']=difficulty if isinstance(difficulty,dict) else {}
        public.append(item)
    solution_by_id={}
    if answers is not None:
        if not isinstance(answers,list) or len(answers)!=len(public): raise ValueError('答案数量与题目不一致。')
        for answer in answers:
            if not isinstance(answer,dict) or answer.get('puzzle_id') not in ids or answer['puzzle_id'] in solution_by_id:
                raise ValueError('答案题号无效或重复。')
            solution_by_id[answer['puzzle_id']]=answer.get('solution')
        for item in public:
            errors=ADAPTERS[item['type_id']].validate_solution(item,solution_by_id[item['puzzle_id']])
            if errors: raise ValueError('答案不符合题面：'+'; '.join(errors))
    font,path,font_hash=_font(font_path)
    buffer=BytesIO(); canvas=Canvas(buffer,pagesize=(width*MM,height*MM),pageCompression=1,invariant=1)
    canvas.setTitle(spec['product']['title']+(' - 答案' if answers is not None else ''))
    canvas.setAuthor('Puzzle Publisher')
    canvas.setSubject('中文纸笔谜题；打印时使用实际大小 100%。')
    pages=[]
    def start(role):
        number=len(pages)+1
        return _Page(canvas,font,width,height,_safe(p,width,height,number),role,number)
    if spec['product']['include_cover']:
        page=start('cover'); left,top,right,bottom=page.safe
        title=spec['product']['title']+(' · 答案' if answers is not None else '')
        end=page.wrap(title,left+.2,top+10,right-left-.4,24 if large else 22,role='publication_title')
        page.line(left+.3,end+4,right-.3,end+4,1.2)
        y=end+13
        lines=[f'共 {len(public)} 题 · 中文规则 · 每页一题',
               '请按实际大小 100% 打印。不要使用“适合纸张”缩放。',
               '题目与答案分别成册，使用铅笔作答。',
               '难度为模型预评级，尚未经过目标人群试做校准。']
        if p['duplex']=='short_edge': lines.append('双面选择短边翻页；装订留白在上、下边交替。页面保持正向。')
        elif p['duplex']=='long_edge': lines.append('双面选择长边翻页；装订留白在内侧交替。')
        for text in lines: y=page.wrap(text,left,y,right-left,14 if large else 11)+3
        if y>bottom-10: raise ValueError('封面空间不足，文字将与页码重叠。')
        if right-left>=100.5:
            ruler_y=max(y+9,bottom-19)
            page.text('校准线：打印后应长 100 毫米',left,ruler_y-7,11,role='calibration')
            page.line(left+.3,ruler_y,left+100.3,ruler_y,.6)
            page.line(left+.3,ruler_y-1,left+.3,ruler_y+1,.6)
            page.line(left+100.3,ruler_y-1,left+100.3,ruler_y+1,.6)
        _footer(page); pages.append(page.finish())
    type_order=list(dict.fromkeys(item['type_id'] for item in public))
    for type_index,name in enumerate(type_order if spec['product']['kind']=='book' else []):
        page=start('rules'); left,top,right,bottom=page.safe
        page.text(NAMES[name]+' · 玩法',left+.1,top+1,20,role='heading')
        _decoration(page,theme,p['profile']); y=top+22
        if type_index==0 and not spec['product']['include_cover']:
            y=page.wrap(spec['product']['title'],left,y,right-left,14 if large else 12,role='publication_title')+4
        for i,text in enumerate(RULES[name],1): y=page.wrap(f'{i}. '+text,left,y,right-left,14 if large else 11,role='rule')+3
        y=_example(page,name,y+3,large)+5
        end=page.wrap('这些小例只用于说明规则，不属于本册题目。作答前请核对题号，完成后再打开答案文件。',left,y,right-left,14 if large else 11,role='rule')
        if end>bottom-10: raise ValueError('规则页空间不足，文字将与页码重叠。')
        page.record['example_validation']='independent_direct_rule_check'
        _footer(page); pages.append(page.finish())
    semantic_hashes=[]
    for item in public:
        page=start('answer' if answers is not None else 'puzzle'); left,top,right,bottom=page.safe
        name=item['type_id']; n=item['params'].get('size',item['params'].get('rows'))
        page.record['puzzle_id']=item['puzzle_id']
        digest=stable_hash({k:item[k] for k in ('type_id','ruleset_version','params','clues')})
        page.record['puzzle_semantic_hash']=digest; semantic_hashes.append({'puzzle_id':item['puzzle_id'],'hash':digest})
        page.text(f'{NAMES[name]} {item["puzzle_id"]}',left+.1,top+1,20,role='heading')
        _decoration(page,theme,p['profile'])
        difficulty=item['difficulty'].get('label')
        difficulty_label={'easy':'基础','normal':'进阶'}.get(difficulty,'未评级')
        meta_top=top+19
        if spec['product']['kind']=='sheet':
            meta_top=page.wrap(spec['product']['title'],left,meta_top,right-left,14 if large else 12,role='publication_title')+2
        page.text(f'{n}×{n} · '+('答案' if answers is not None else '题目')+f' · {difficulty_label}',left,meta_top,14 if large else 11,role='puzzle_metadata')
        short=SHORT_RULES[name]
        if spec['product']['kind']=='sheet':
            short={'sudoku':f'填入 1 至 {n}：每行、每列、每个 {2 if n==4 else 3}×{2 if n==4 else 3} 粗线宫内数字均不重复。',
                   'nonogram':'行线索从左往右，列线索从上往下。数字表示连续黑格数，各段至少隔一白格；0 表示全白。',
                   'maze':'从空心圆入口走到双圆出口。不穿墙、不斜走；不必走遍所有格。'}[name]
        rules_end=page.wrap(short,left,meta_top+9,right-left,14 if large else 11,role='short_rule')
        board_top=max(top+47,rules_end+5)
        geometry=_geometry(page,item,board_top,bottom-13,large)
        page.record['geometry']=geometry
        solution=solution_by_id[item['puzzle_id']] if answers is not None else None
        if name=='maze': _maze(page,item,geometry,solution,large)
        else: _grid(page,item,geometry,solution)
        legend='模型预评级，尚未人群校准。'
        if name=='sudoku' and answers is not None: legend='加粗为原始给定；其余为补填。'
        page.text(legend,left,bottom-10,11 if large else 9,role='legend')
        _footer(page); pages.append(page.finish())
    canvas.save(); data=buffer.getvalue()
    reader=PdfReader(BytesIO(data))
    embedded=False
    for page in reader.pages:
        for reference in page['/Resources']['/Font'].values():
            resource=reference.get_object()
            if '/FontDescriptor' in resource:
                descriptor=resource['/FontDescriptor']
                if '/FontFile2' in descriptor or '/FontFile3' in descriptor: embedded=True
    if not embedded: raise ValueError('PDF 未包含嵌入的 Unicode 字体。')
    destination=Path(destination)
    destination.write_bytes(data)
    return {'page_count':len(pages),'pages':pages,'font':{'path':str(path),'sha256':font_hash,'name':font,'embedded':embedded},
            'warnings':['难度尚未经过目标人群校准；实体打印与试做需另行验证。'],
            'semantic_puzzle_hashes':semantic_hashes,'duplex':p['duplex'],
            'coordinate_system':'content_bbox_and_measured_text_top_left_xyxy; board_bbox_and_drawing_objects_pdf_bottom_left_xywh',
            'answer_document':answers is not None,
            'renderer_version':'0.1.0','pdf_sha256':sha256(data).hexdigest()}


def render_calibration(spec: dict, destination: Path, *, font_path: Path|None=None) -> dict:
    """Create one optional physical-print test sheet, outside puzzle page counts.

    A vertical ruler fits even narrow A5 pages with large binding margins.
    This file measures printer scaling and thin-line visibility; it is not
    evidence that an actual printer was tested.
    """
    p,theme,width,height,large=_config(spec)
    font,path,font_hash=_font(font_path)
    stream=BytesIO(); canvas=Canvas(stream,pagesize=(width*MM,height*MM),pageCompression=1,invariant=1)
    canvas.setTitle('打印校准页')
    canvas.setAuthor('Puzzle Publisher')
    page=_Page(canvas,font,width,height,_safe(p,width,height,1),'calibration',1)
    left,top,right,bottom=page.safe
    page.text('打印校准页',left+.1,top+1,20,role='heading')
    end=page.wrap('使用实际大小 100% 打印。用直尺检查下方竖线应长 100 毫米；观察细线是否完整。',left,top+14,right-left,14 if large else 11)
    start=max(top+42,end+4)
    if start+100>bottom-5: raise ValueError('校准页空间不足，无法保持 100 毫米尺的实际尺寸。')
    ruler_x=left+2
    page.line(ruler_x,start,ruler_x,start+100,.6)
    for tick in range(0,101,10):
        page.line(ruler_x-1,start+tick,ruler_x+1,start+tick,.6)
    page.text('0',ruler_x+2,start,14 if large else 11,role='ruler_label')
    page.text('100毫米',ruler_x+2,start+94,14 if large else 11,role='ruler_label')
    sample_x=left+20
    for index,cell in enumerate((7,9,10)):
        sample_y=start+index*20
        page.rect(sample_x,sample_y,cell,cell,.6)
        page.text(f'{cell}毫米方格',sample_x+13,sample_y+1,14 if large else 11,role='cell_label')
    for index,weight in enumerate((.5,.6,1.2)):
        line_y=start+63+index*12
        page.line(sample_x,line_y,sample_x+15,line_y,weight)
        page.text(f'{weight:g} 磅',sample_x+18,line_y-2,14 if large else 11,role='line_label')
    record=page.finish();canvas.save();data=stream.getvalue()
    embedded=any('/FontDescriptor' in font_ref.get_object() and
                 any(key in font_ref.get_object()['/FontDescriptor'] for key in ('/FontFile2','/FontFile3'))
                 for pdf_page in PdfReader(BytesIO(data)).pages
                 for font_ref in pdf_page['/Resources']['/Font'].values())
    if not embedded: raise ValueError('校准 PDF 字体未嵌入。')
    Path(destination).write_bytes(data)
    return {'page_count':1,'pages':[record],'font':{'path':str(path),'sha256':font_hash,'name':font,'embedded':embedded},
            'ruler_length_mm':100,'ruler_orientation':'vertical','test_line_widths_pt':[.5,.6,1.2],
            'test_cell_sizes_mm':[7,9,10],'physical_print_executed':False,
            'pdf_sha256':sha256(data).hexdigest()}
