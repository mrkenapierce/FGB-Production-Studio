#!/usr/bin/env python3
"""Read disk space only; request the same approved cleaner if critical."""
import pathlib
import shutil
import subprocess

ROOT = pathlib.Path("/srv/cnt-archive")

def main():
    if ROOT.resolve() != ROOT or not (ROOT / "rolling").is_dir():
        raise SystemExit("ALERT invalid CNT archive root")
    free = shutil.disk_usage(ROOT / "rolling").free // 1048576
    if free < 5000:
        print(f"ALERT DISK_EMERGENCY {free} MB free; requesting existing cleanup service", flush=True)
        subprocess.run(["systemctl", "start", "--no-block", "epic-archive-cleanup-cnt.service"], check=True, timeout=15)
    elif free < 10000:
        print(f"ALERT DISK_LOW {free} MB free", flush=True)
    else:
        print(f"DISK_OK {free} MB free", flush=True)

if __name__ == "__main__":
    main()
