"""Measure, plan and assemble a closed noon archive without touching live capture."""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
from dataclasses import dataclass

import preserve

LIMIT = 0.35
DURATION_TOLERANCE = 1.0
MIN_OUTPUT_HEADROOM = 7 * 1024**3

class Incomplete(RuntimeError):
    """No contiguous, validated audio/video source for the requested time."""

@dataclass(frozen=True)
class Piece:
    path: Path
    seek: float
    length: float

def plan(spans, left, right):
    """Use absolute clock overlap, trimming duplicate overlaps exactly once."""
    if not math.isfinite(left) or not math.isfinite(right) or right<=left:
        raise ValueError('invalid requested interval')
    spans=sorted((a,b,p) for a,b,p in spans if a<right and b>left and a<b)
    cursor=left
    missing=0.0
    pieces=[]
    while cursor<right-1e-6:
        viable=[(b,a,p) for a,b,p in spans if a<=cursor+1e-6 and b>cursor+1e-6]
        if not viable:
            future=[a for a,b,p in spans if a>cursor]
            boundary=min(min(future,default=right),right)
            gap=boundary-cursor
            missing+=gap
            if gap>LIMIT or missing>LIMIT:
                raise Incomplete(f'coverage gap starts {cursor-left:.3f}s into noon, at least {gap:.3f}s')
            cursor=boundary
            continue
        b,a,p=max(viable)
        stop=min(b,right)
        pieces.append(Piece(p, cursor-a, stop-cursor))
        cursor=stop
    if not pieces:
        raise Incomplete('no audio/video coverage')
    return pieces

def protected_plan(folder, left, right, measure=preserve.probe):
    spans=[]
    for start,path,before in preserve.inventory(folder):
        if start>=right or start+preserve.MAX_SEGMENT<=left:
            continue
        try:
            duration=measure(path)
            stable=preserve.identity(path.lstat())==preserve.identity(before)
            if stable and math.isfinite(duration) and 0<duration<=preserve.MAX_SEGMENT:
                spans.append((start,start+duration,path))
        except (OSError, ValueError, KeyError, Incomplete, subprocess.SubprocessError):
            continue
    return plan(spans,left,right)

def ffmpeg_args(pieces, output):
    cmd=['nice','-n','19','ionice','-c','3','ffmpeg','-nostdin','-hide_banner','-loglevel','error','-xerror',
         '-filter_complex_threads','1','-y']
    filters=[]
    labels=[]
    for i,p in enumerate(pieces):
        cmd+=['-threads','1','-ss',f'{p.seek:.6f}','-t',f'{p.length+0.5:.6f}','-i',str(p.path)]
        filters += [
            f'[{i}:v:0]trim=duration={p.length:.6f},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[v{i}]',
            f'[{i}:a:0]atrim=duration={p.length:.6f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo[a{i}]',
        ]
        labels.append(f'[v{i}][a{i}]')
    filters.append(''.join(labels)+f'concat=n={len(pieces)}:v=1:a=1[v][a]')
    cmd+=['-filter_complex',';'.join(filters),'-map','[v]','-map','[a]',
          '-c:v','libx264','-preset','ultrafast','-crf','22','-threads','1',
          '-fps_mode','vfr','-c:a','aac','-b:a','128k','-f','mpegts',str(output)]
    return cmd

def assemble(pieces, target, expected, measure, *, timeout=2400, min_headroom=MIN_OUTPUT_HEADROOM):
    if target.exists() or target.is_symlink():
        raise FileExistsError(target.name)
    if preserve.shutil.disk_usage(target.parent).free < min_headroom:
        raise RuntimeError('insufficient disk headroom for noon assembly')
    handle,name=tempfile.mkstemp(prefix=f'.{target.stem}.',suffix='.part',dir=target.parent)
    os.close(handle)
    part=Path(name)
    try:
        subprocess.run(ffmpeg_args(pieces,part),check=True,timeout=timeout,capture_output=True)
        duration=measure(part)
        if not math.isfinite(duration) or abs(duration-expected)>DURATION_TOLERANCE:
            raise RuntimeError(f'assembled output duration {duration:.3f}s differs from {expected:.3f}s')
        with part.open('rb') as finished:
            os.fsync(finished.fileno())
        os.link(part,target)  # atomic, and never replaces an existing receipt
        fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        part.unlink(missing_ok=True)

def from_worker(folder, target, window, recorder, on_assemble=lambda: None):
    """Use the installed worker's own packet and duration verification."""
    left=window['windowStart'].timestamp()
    right=window['windowEnd'].timestamp()
    def measure(path):
        report=recorder.probe_media(path)
        if not report.get('audioVerified') or not report.get('videoVerified') or report.get('timelineGapCount',0):
            raise Incomplete('missing audio/video or a timeline gap')
        return preserve.probe(path)
    def verify(path):
        report=recorder.probe_media(path)
        good,_,reason=recorder.validate_probe(report,False)
        if not good or report.get('timelineGapCount',0):
            raise RuntimeError(reason or 'output validation failed')
        output=subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=noprint_wrappers=1:nokey=1',str(path)],text=True,timeout=15)
        return float(output.strip())
    if not folder.is_dir():
        raise Incomplete('protected source directory is absent')
    try:
        pieces=protected_plan(folder,left,right,measure)
    except FileNotFoundError as exc:
        raise Incomplete('protected source not ready') from exc
    on_assemble()
    assemble(pieces,target,right-left,verify)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('date',type=dt.date.fromisoformat)
    parser.add_argument('--hold',type=Path,default=Path('/srv/epic-power-hour/archive-hold'))
    a=parser.parse_args()
    left,right=preserve.noon(a.date)
    pieces=protected_plan(a.hold/a.date.isoformat(), left, right)
    print(json.dumps({'pieces':len(pieces),'duration':sum(p.length for p in pieces),'leading_trim':pieces[0].seek,'coverage':'complete'}))
    return 0

if __name__=='__main__':
    raise SystemExit(main())
