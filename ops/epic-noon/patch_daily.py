"""Replace only the legacy exact-grid assembly block in the deployed noon worker."""
import ast
from pathlib import Path
import sys

START = '    expected=[folder/("live-"'
END = '    except Exception as e:'
NEW = '''    import noon_assemble
    try:
        noon_assemble.from_worker(folder, target, w, rec, lambda: status("recording"))
        print("Assembled verified archive",date,flush=True)
    except noon_assemble.Incomplete:
        print("Awaiting complete protected archive",date,flush=True)
'''

def patch(src):
    lines=src.splitlines(keepends=True)
    starts=[i for i,l in enumerate(lines) if l.startswith(START)]
    if len(starts)!=1:
        raise ValueError('unknown noon worker assembly block')
    i=starts[0]
    j=next((n for n in range(i+1,min(len(lines),i+32)) if lines[n].startswith(END)),None)
    if j is None:
        raise ValueError('unknown noon worker error boundary')
    old=''.join(lines[i:j])
    if 'if not all(f.is_file() for f in expected)' not in old or '"3600"' not in old or 'part.replace(target)' not in old:
        raise ValueError('unexpected legacy assembly; no replacement')
    out=''.join(lines[:i])+NEW+''.join(lines[j:])
    ast.parse(out)
    return out

if __name__=='__main__':
    Path(sys.argv[2]).write_text(patch(Path(sys.argv[1]).read_text()))
