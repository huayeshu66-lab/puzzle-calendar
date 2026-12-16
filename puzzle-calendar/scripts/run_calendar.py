#!/usr/bin/env python3
"""Portable daily-calendar entry point; use quickstart.py to prepare dependencies."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import secrets
import shutil
import sys
import tempfile

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))
STYLES = ('minimal', 'warm-editorial', 'swiss-type', 'eastern-book', 'newsprint',
          'botanical', 'geometric', 'cyber-noir')
NATIVE = {'sudoku': (4, 9), 'nonogram': (5, 10), 'maze': (10, 15)}


def parser():
    p = argparse.ArgumentParser(description='生成中文日期谜题 PDF、独立答案与玩法；不覆盖已有文件夹。')
    dates = p.add_mutually_exclusive_group(required=True)
    dates.add_argument('--date', help='单页日期 YYYY-MM-DD')
    dates.add_argument('--start', help='日期范围起点 YYYY-MM-DD，配合 --end')
    p.add_argument('--end', help='日期范围终点（包含当天）')
    p.add_argument('--output', required=True, help='新建的输出文件夹')
    p.add_argument('--types', default='sudoku:9,nonogram:5,maze:10',
                   help='轮流使用的 type:size；数独 sudoku:4/9，数织 nonogram:5/10，矩形迷宫 maze:10/15')
    p.add_argument('--difficulty', choices=('easy', 'normal', 'mixed'), default='easy')
    p.add_argument('--seed', help='可复现的出题种子；省略则随机创建并保存')
    p.add_argument('--style', choices=STYLES, default='minimal')
    titles = p.add_mutually_exclusive_group()
    titles.add_argument('--show-puzzle-title', action='store_true', default=True,
                        help='在题页及答案页显示题型名称（默认）。')
    titles.add_argument('--hide-puzzle-title', action='store_false', dest='show_puzzle_title',
                        help='隐藏题页及答案页的题型名称，保留答案标记和独立玩法册名称。')
    p.add_argument('--paper', choices=('A4', 'A5'), default='A5')
    p.add_argument('--print-mode', choices=('bw', 'color'), default='bw')
    p.add_argument('--font', help='自备可嵌入的中文 TTF/TTC；默认随包常用字字体')
    p.add_argument('--serif-font', help='自备中文衬线 TTF/TTC；默认随包字体')
    p.add_argument('--timeout', type=float, default=600, help='出题预算秒数，默认 600')
    p.add_argument('--validate-only', action='store_true', help=argparse.SUPPRESS)
    return p


def validate(args):
    from calendar_plan import plan_calendar
    if args.date and args.end:
        raise ValueError('--date cannot be combined with --end')
    if args.start and not args.end:
        raise ValueError('date range requires both --start and --end')
    plan = plan_calendar({'date_range': {'start': args.date or args.start,
                                        'end': args.date or args.end},
                          'calendar_form': 'daily', 'cadence': 'daily', 'puzzles_per_slot': 1})
    output = Path(args.output).expanduser().absolute()
    if output.exists() or output.is_symlink():
        raise ValueError(f'output already exists; choose a new folder: {output}')
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError('--timeout must be a positive finite number')
    seen = set()
    for token in args.types.split(','):
        name, sep, size = token.strip().partition(':')
        if not sep or not size.isascii() or not size.isdigit() or int(size) not in NATIVE.get(name, ()):
            raise ValueError(f'unsupported native type:size: {token}; extended puzzles need their documented backends')
        choice = (name, int(size))
        if choice in seen:
            raise ValueError('duplicate type:size entry')
        seen.add(choice)
        if choice == ('sudoku', 4) and args.difficulty == 'normal':
            raise ValueError('sudoku:4 only supports easy or mixed difficulty')
    fonts = {}
    for role, supplied, filename in (
        ('sans', args.font, 'PuzzleCalendarSans-Regular.ttf'),
        ('serif', args.serif_font, 'PuzzleCalendarSerif-Regular.ttf')):
        path = Path(supplied).expanduser().resolve() if supplied else SKILL / 'assets/fonts' / filename
        if not path.is_file() or path.suffix.lower() not in ('.ttf', '.ttc'):
            raise ValueError(f'{role} font must be an existing TTF/TTC file: {path}')
        fonts[role] = path
    manifest = json.loads((SKILL / 'assets/font-sources.json').read_text(encoding='utf-8'))
    for font in manifest['fonts']:
        role = font['id']
        if (role == 'sans' and args.font) or (role == 'serif' and args.serif_font):
            continue
        if sha256(fonts[role].read_bytes()).hexdigest() != font['sha256']:
            raise ValueError(f'{role} bundled font hash mismatch; download a fresh package')
    if not (SKILL / 'vendor/puzzle-publisher/runtime/puzzle_engine/api.py').is_file():
        raise ValueError('bundled puzzle-publisher is missing; download a complete package')
    return plan, output, fonts


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def publish(stage, output):
    output.mkdir()  # Exclusive reservation: a concurrent creator cannot be overwritten.
    try:
        for file in stage.iterdir():
            file.rename(output / file.name)
    except BaseException:
        shutil.rmtree(output)
        raise


def generate(args, plan, output, fonts):
    from content_records import generate_records
    from render_calendar import render_calendar
    seed = args.seed if args.seed is not None else secrets.token_hex(16)
    publisher = SKILL / 'vendor/puzzle-publisher'
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.puzzle-calendar-', dir=output.parent) as temp:
        stage = Path(temp) / 'result'
        stage.mkdir()
        private = stage / 'production-private'
        private.mkdir()
        save(private / 'plan.json', plan)
        request = {k: v for k, v in vars(args).items() if k != 'validate_only'}
        request.update(seed=seed, output=str(output), font=str(fonts['sans']), serif_font=str(fonts['serif']))
        save(private / 'request.json', request)
        print('正在生成并验证谜题……', file=sys.stderr, flush=True)
        records = generate_records(plan, publisher_dir=str(publisher), seed=seed,
                                   types=args.types, difficulty=args.difficulty,
                                   total_timeout=args.timeout)
        save(private / 'records.json', records)
        if records['state'] != 'complete':
            save(stage / 'status.json', {'status': 'incomplete', 'printable': False,
                                        'reason': 'generation budget exhausted or no accepted puzzle',
                                        'records': 'production-private/records.json'})
            publish(stage, output)
            print(json.dumps({'error': '未在预算内完成，已保存进度；没有交付可打印成品。',
                              'checkpoint': str(output / 'production-private/records.json')}, ensure_ascii=False),
                  file=sys.stderr)
            return 5
        appearance = {'layout': 'classic' if args.style == 'minimal' else 'editorial',
                      'style_id': 'warm-editorial' if args.style == 'minimal' else args.style,
                      'show_puzzle_title': args.show_puzzle_title,
                      'serif_font_path': str(fonts['serif'])}
        print('正在排版并核对日期、答案和字体……', file=sys.stderr, flush=True)
        rendered = Path(temp) / 'rendered'
        try:
            result = render_calendar(plan, records['records'], rendered, publisher_dir=str(publisher),
                                     font=str(fonts['sans']), paper=args.paper, print_mode=args.print_mode,
                                     instructions='reference', appearance=appearance)
        except Exception as error:
            save(stage / 'status.json', {'status': 'render_failed', 'printable': False,
                                        'error': str(error), 'error_type': type(error).__name__,
                                        'records': 'production-private/records.json'})
            publish(stage, output)
            print(f'已保留题目与答案记录：{output / "production-private"}', file=sys.stderr)
            raise
        for file in rendered.iterdir():
            file.rename(stage / file.name)
        (stage / '先读我.txt').write_text(
            'publication.pdf：日历题页。\nanswers.pdf：独立答案，请分开查看。\n'
            'guide.pdf：玩法。calibration.pdf：打印尺寸校准页。\n'
            f'纸幅 {args.paper}；以实际大小／100% 单面试印。\n'
            'production-private：包含答案的制作记录，分享题页时无需附上。\n'
            '已做程序验解、日期与 PDF 字体检查；仍需查看最终画面、实物试印和真人难度反馈。\n',
            encoding='utf-8')
        publish(stage, output)
    print(json.dumps({'status': result['status'], 'output_dir': str(output), 'pages': result['pages'],
                      'question_pdf': str(output / 'publication.pdf'),
                      'answer_pdf': str(output / 'answers.pdf'), 'seed': seed,
                      'visual_review': 'pending', 'physical_print': 'pending'}, ensure_ascii=False))
    return 0


def main(argv=None):
    # Keep JSON paths and Chinese diagnostics readable in redirected Windows
    # terminals as well as UTF-8 hosts; this changes only this process's streams.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    args = parser().parse_args(argv)
    try:
        plan, output, fonts = validate(args)
        if args.validate_only:
            print(json.dumps({'status': 'valid', 'pages': len(plan['plan']['pages']),
                              'output_dir': str(output)}, ensure_ascii=False))
            return 0
        return generate(args, plan, output, fonts)
    except (ValueError, KeyError, TypeError, OSError, ImportError) as error:
        print(json.dumps({'error': str(error), 'error_type': type(error).__name__}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
