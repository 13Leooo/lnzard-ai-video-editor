"""Read-only audio timing diagnostics. No application configuration is loaded.

The pass criterion is the unshifted output versus a sequential master decode.
Best-lag measurements are diagnostics only: they never turn a failure into a pass.
"""
import argparse
import json
import subprocess
import sys

import numpy as np
from scipy.signal import correlate, correlation_lags

SR = 48000


def decode(path, duration, seek=None):
    args = ['ffmpeg', '-nostdin', '-v', 'error']
    if seek is not None:
        args += ['-ss', str(seek)]
    args += ['-i', str(path), '-t', str(duration), '-map', '0:a:0', '-ac', '1', '-ar', str(SR), '-f', 'f32le', '-']
    result = subprocess.run(args, capture_output=True, check=True, timeout=300)
    return np.frombuffer(result.stdout, dtype='<f4')


def correlation(a, b):
    if len(a) != len(b) or len(a) < SR or np.std(a) < 1e-8 or np.std(b) < 1e-8:
        return None
    value = float(np.corrcoef(a, b)[0, 1])
    return value if np.isfinite(value) else None


def metadata(path):
    args = ['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)]
    data = json.loads(subprocess.run(args, capture_output=True, check=True, timeout=60).stdout)
    audio = next(s for s in data['streams'] if s['codec_type'] == 'audio')
    return {'container_start': float(data.get('format', {}).get('start_time', 0)),
            **{k: audio.get(k) for k in ('codec_name', 'sample_rate', 'start_time', 'duration', 'time_base')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, help='Master camera recording, read-only')
    parser.add_argument('--output', required=True, help='Rendered MP4, read-only')
    parser.add_argument('--start-frame', type=int, default=120)
    parser.add_argument('--duration-frames', type=int, default=450)
    args = parser.parse_args()
    if args.start_frame < 0 or args.duration_frames < 150 or args.start_frame + args.duration_frames > 18000:
        parser.error('Use a nonnegative start, duration >=5 seconds, total <=600 seconds')
    source, output = metadata(args.source), metadata(args.output)
    offset = max(0, float(source['start_time'] or source['container_start']) - source['container_start'])
    start = args.start_frame * 1600
    count = args.duration_frames * 1600
    full = decode(args.source, (start + count) / SR + 1)
    # Mirror only the documented container-origin clock, not the render filter.
    full = np.pad(full, (round(offset * SR), 0))
    expected = full[start:start + count]
    actual = decode(args.output, count / SR + 1)[:count]
    windows = []
    for second in range(0, int(count / SR) - 1, 3):
        section = slice(second * SR, (second + 2) * SR)
        windows.append({'second': second, 'correlation': correlation(actual[section], expected[section])})
    seek = decode(args.source, count / SR, args.start_frame / 30)[:count]
    probe = actual[:2 * SR]
    lags = correlation_lags(len(full), len(probe))
    scores = correlate(full, probe, method='fft')
    scores[(lags < 0) | (lags + len(probe) > len(full))] = -np.inf
    best = int(lags[int(np.argmax(scores))])
    passed = len(actual) == count and len(expected) == count and all(w['correlation'] is not None and w['correlation'] > .9 for w in windows)
    report = {'ffmpeg': subprocess.run(['ffmpeg', '-version'], capture_output=True, text=True, check=True).stdout.splitlines()[0],
              'source_metadata': source, 'output_metadata': output, 'expected_start_frame': args.start_frame,
              'expected_start_sample_48khz': start, 'actual_samples': len(actual), 'expected_samples': len(expected),
              'zero_lag_windows': windows, 'diagnostic_only_best_source_second': best / SR,
              'diagnostic_only_offset_error_samples': best - start,
              'input_seek_vs_sequential_correlation': correlation(seek[:2 * SR], expected[:2 * SR]),
              'passed_without_alignment': passed}
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if passed else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError) as error:
        print(f'Diagnostic failed: {type(error).__name__}; verify input paths and FFmpeg.', file=sys.stderr)
        sys.exit(2)
