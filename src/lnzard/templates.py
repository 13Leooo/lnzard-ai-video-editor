"""Append-only, path-free cut templates. No media, settings or history mutation."""
import copy
from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import sqlite3
import unicodedata
import uuid

from .edit_plan import MODES, validate_plan

SCHEMA = 'lnzard.fixed-template.v1'
UNSUPPORTED = ['ズーム', 'テロップ', 'ドロップの映像演出']


def validate_template(value):
    if not isinstance(value, dict) or value.get('schema_version') != SCHEMA:
        raise ValueError('未対応の固定テンプレートです')
    if value.get('seconds') not in MODES or type(value.get('seconds')) is not int:
        raise ValueError('テンプレートの尺が不正です')
    bpm = value.get('reference_bpm')
    if bpm is not None and (type(bpm) not in (float, int) or not math.isfinite(bpm) or not 20 <= bpm <= 400):
        raise ValueError('テンプレートのBPMが不正です')
    cuts = value.get('cuts')
    if not isinstance(cuts, list) or not 1 <= len(cuts) <= 1000:
        raise ValueError('テンプレートのカット数が不正です')
    for cut in cuts:
        if not isinstance(cut, dict):
            raise ValueError('テンプレートのカットが不正です')
        beats = cut.get('beats')
        if type(beats) not in (int, float) or not math.isfinite(beats) or not .01 <= beats <= 600:
            raise ValueError('テンプレートの拍数が不正です')
        role = cut.get('camera')
        if role is not None and (type(role) is not int or not 0 <= role < 16):
            raise ValueError('テンプレートのカメラ指定が不正です')
        if cut.get('section') not in ('normal', 'buildup', 'drop'):
            raise ValueError('テンプレートの曲構成が不正です')
    return value


def capture(plan):
    validate_plan(plan)
    bpm = plan.get('music_analysis', {}).get('bpm')
    # A missing BPM remains unknown in the record. 120 is an explicit timing
    # fallback, not a claim that the original track was measured at 120 BPM.
    basis = bpm or 120
    cameras = {s['id']: i for i, s in enumerate(plan['sources'])} if plan.get('multicam') else {}
    analysis = plan.get('music_analysis', {})
    audio_in = (plan.get('audio') or {}).get('source_in_frame', 0)
    def section(cut):
        if cut.get('section', cut.get('reason')) in ('buildup', 'drop'):
            return cut.get('section', cut.get('reason'))
        a, b = (cut['timeline_in_frame'] + audio_in) / 30, (cut['timeline_out_frame'] + audio_in) / 30
        if any(a <= d['time_seconds'] < b for d in analysis.get('drops', [])):
            return 'drop'
        if any(d['start_seconds'] <= a < d['end_seconds'] for d in analysis.get('buildups', [])):
            return 'buildup'
        return 'normal'
    return validate_template({
        'schema_version': SCHEMA, 'seconds': plan['output']['duration_frames'] // 30,
        'reference_bpm': bpm, 'timing_basis': 'beats' if bpm else 'fallback_120',
        'cuts': [{'beats': (s['timeline_out_frame'] - s['timeline_in_frame']) / 30 * basis / 60,
                  'camera': cameras.get(s['source_id']),
                  'section': section(s)} for s in plan['segments']],
        'effects': {key: {'status': 'unsupported', 'value': None} for key in ('zoom', 'telop', 'drop_visual')},
        'unsupported': UNSUPPORTED,
    })


def layout(template, analysis, total, audio_in=0):
    """Repeat/truncate the ordered beat pattern; snap locally to new song events."""
    validate_template(template)
    bpm = analysis.get('bpm') or template['reference_bpm'] or 120
    warnings = ['固定テンプレートはカット構成のみ再現します。ズーム・テロップ・ドロップ映像演出は未対応です。']
    if not template['reference_bpm'] or not analysis.get('bpm'):
        warnings.append('BPM未検出のため保存BPMまたは120 BPMを基準にします。音楽との一致は保証しません。')
    beats = sorted({round(t * 30) - audio_in for t in analysis.get('beats_seconds', []) if 0 < round(t * 30) - audio_in < total})
    drops = [round(d['time_seconds'] * 30) - audio_in for d in analysis.get('drops', [])]
    builds = [round(d['start_seconds'] * 30) - audio_in for d in analysis.get('buildups', [])]
    result, cursor, step = [], 0, 0
    while cursor < total:
        cut = template['cuts'][step % len(template['cuts'])]
        end = min(total, cursor + max(1, round(cut['beats'] * 60 / bpm * 30)))
        # The NEXT shot's section describes the boundary we are approaching.
        upcoming = template['cuts'][(step + 1) % len(template['cuts'])]['section']
        events = drops if upcoming == 'drop' else builds if upcoming == 'buildup' else []
        window = max(1, round(2 * 60 / bpm * 30))
        section_events = [t for t in events if cursor < t < total and abs(t-end) <= window]
        near = section_events or [t for t in beats if cursor < t < total and abs(t-end) <= max(1, round(30 * 60 / bpm / 2))]
        if end < total and near:
            end = min(near, key=lambda t: abs(t-end))
        elif end < total and events:
            warnings.append('近くに曲構成の対応点がなく、拍数で配置したカットがあります。')
        result.append({**cut, 'in': cursor, 'out': end})
        cursor, step = end, step + 1
        if step > 2700:
            raise ValueError('テンプレート適用後のカット数が多すぎます')
    if step != len(template['cuts']):
        warnings.append('編集尺に合わせてカットの並びを繰り返し、または末尾で打ち切りました。')
    return result, list(dict.fromkeys(warnings))


class TemplateStore:
    def __init__(self, state):
        self.path = Path(state) / 'fixed-templates.sqlite3'
        if self.path.is_symlink():
            raise ValueError('テンプレートDBにリンクは使えません')
        with self.connect() as db:
            app_id = db.execute('PRAGMA application_id').fetchone()[0]
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if app_id not in (0, 0x4C4E5A54) or (app_id == 0 and tables):
                raise ValueError('固定テンプレート専用DBではありません')
            if app_id and db.execute('PRAGMA user_version').fetchone()[0] != 1:
                raise ValueError('未対応のテンプレートDBバージョンです')
            db.execute('PRAGMA application_id=1280203348')
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE IF NOT EXISTS templates (id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(name,version))')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, name, plan, *, source_job_id=None):
        name = unicodedata.normalize('NFC', name.strip())
        if not name or len(name) > 80 or any(unicodedata.category(c).startswith('C') for c in name):
            raise ValueError('テンプレート名は制御文字を含まない1〜80文字で入力してください')
        data = capture(plan)
        if source_job_id is not None:
            if not re.fullmatch('[a-f0-9]{32}', source_job_id):
                raise ValueError('保存元の編集ジョブIDが不正です')
            data['source_job_id'] = source_job_id
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('SELECT COALESCE(MAX(version),0)+1 FROM templates WHERE name=?', (name,)).fetchone()[0]
            key = uuid.uuid4().hex
            db.execute('INSERT INTO templates(id,name,version,data) VALUES (?,?,?,?)', (key,name,version,json.dumps(data,allow_nan=False)))
        return self.get(key)

    def get(self, key):
        if not re.fullmatch('[a-f0-9]{32}', key):
            raise ValueError('テンプレートIDが不正です')
        with self.connect() as db:
            row = db.execute('SELECT id,name,version,data,created_at FROM templates WHERE id=?', (key,)).fetchone()
        if not row:
            raise ValueError('固定テンプレートが見つかりません')
        data = validate_template(json.loads(row[3]))
        return copy.deepcopy({**data, 'id': row[0], 'name': row[1], 'version': row[2], 'created_at': row[4]})

    def list(self):
        with self.connect() as db:
            ids = [r[0] for r in db.execute('SELECT id FROM templates ORDER BY rowid DESC')]
        return [self.get(key) for key in ids]
