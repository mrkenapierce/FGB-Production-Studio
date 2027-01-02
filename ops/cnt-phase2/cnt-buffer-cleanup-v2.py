#!/usr/bin/env python3
"""CNT periodic cleanup: fail closed on dependencies and unpublished noon media.

Three-hour minimum recovery buffer, dry run by default. Disk watch never
relaxes protection. No livestream actions.
"""
import argparse, datetime, fcntl, importlib.util, json, math, os, pathlib, re, shutil, stat, subprocess, sys, time
from zoneinfo import ZoneInfo
ROOT = pathlib.Path("/srv/cnt-archive")
CHICAGO = ZoneInfo("America/Chicago")
MIN_AGE = 10800
WARN_MB, EMERGENCY_MB = 10000, 5000
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
SEGMENT_RE = re.compile(r"live-(\d{8})-(\d{6})-([+-]\d{4})\.ts")

def segment_id(name):
    m = SEGMENT_RE.fullmatch(name)
    return f"{m[1]}T{m[2]}{m[3]}" if m else None

def noon_dates(start, end):
    """Actual media time overlap, including segments crossing noon and DST."""
    day = datetime.datetime.fromtimestamp(start, CHICAGO).date()
    last = datetime.datetime.fromtimestamp(end, CHICAGO).date()
    dates = set()
    while day <= last:
        noon = datetime.datetime.combine(day, datetime.time(12), CHICAGO).timestamp()
        if start < noon + 3600 and end > noon:
            dates.add(day.isoformat())
        day += datetime.timedelta(days=1)
    return dates

def verified_noon_dates(data):
    dates = data.get("noonVerifiedDates") if isinstance(data, dict) and data.get("ok") is True else None
    if not isinstance(dates, list) or not all(isinstance(d, str) and DATE_RE.fullmatch(d) for d in dates):
        return None
    try:
        return {datetime.date.fromisoformat(d).isoformat() for d in dates}
    except ValueError:
        return None

def disk_state(free_mb):
    return "critical" if free_mb < EMERGENCY_MB else "warning" if free_mb < WARN_MB else "ok"

def aware_epoch(value):
    dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Missing timezone in dependency timestamp")
    return dt.timestamp()

def pending_windows(data):
    dep = data.get("dependencies", {})
    if data.get("ok") is not True or dep.get("complete") is not True or dep.get("nextCursor") is not None:
        raise ValueError("Incomplete dependency inventory; refusing cleanup")
    stamp = aware_epoch(dep["snapshotAt"])
    if not -60 <= time.time()-stamp < 120:
        raise ValueError("Stale dependency snapshot")
    windows=[]
    for d in dep["items"]:
        a=aware_epoch(d["windowStart"])
        b=aware_epoch(d["windowEnd"])
        if b <= a: raise ValueError("Invalid dependency window")
        # Retain every returned dependency, including failed/disabled episodes.
        windows.append((a,b))
    return windows
def eligible(start,end,mtime,now,newest,held,windows,noon_verified=frozenset(),min_age=MIN_AGE):
    # mtime is an additional conservative bound on the actual media end.
    protected_end = max(end, mtime)
    return (not newest and not held and now-protected_end>=max(min_age,MIN_AGE)
            and not any(a<protected_end and b>start for a,b in windows)
            and noon_dates(start, protected_end).issubset(noon_verified))
def file_identity(st):
    # ffprobe can update access time simply by reading the segment.
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_nlink,
            st.st_uid, st.st_gid, st.st_mtime_ns, st.st_ctime_ns)

def run(apply, min_age_hours, disk_watch=False):
    spec=importlib.util.spec_from_file_location("legacy","/opt/epic-archive-cleanup/archive-cleanup.py")
    legacy=importlib.util.module_from_spec(spec);spec.loader.exec_module(legacy)
    state=ROOT/"state"; scan=ROOT/"rolling"
    if ROOT.resolve()!=ROOT or scan.is_symlink() or state.is_symlink() or not scan.is_dir() or not state.is_dir():
        raise ValueError("Invalid archive directories")
    before = shutil.disk_usage(scan).free
    before_mb = before // 1048576
    if disk_watch and before_mb >= EMERGENCY_MB:
        if before_mb < WARN_MB:
            print(f"ALERT DISK_LOW {before_mb} MB free; emergency pass not required")
        return 0
    if before_mb < EMERGENCY_MB:
        print(f"ALERT DISK_EMERGENCY {before_mb} MB free; same protections apply")
    for name in ("cleanup.lock", "retention.lock"):
        if (state/name).is_symlink():
            raise ValueError("Symlink lock")
    if not (state/"retention.lock").is_file():
        raise ValueError("Missing retention lock")
    status={"channel":"cnt","mode":"apply" if apply else "dry-run","eligible_count":0,"eligible_bytes":0,"deleted_count":0,"deleted_bytes":0,"protected_count":0,"error":None,"disk_free_bytes_before":before,"disk_free_mb_before":before_mb,"emergency":before_mb<EMERGENCY_MB,"retention_hours":min_age_hours,"policy":"two-hour-noon-protected-v2"}
    try:
      with (state/"cleanup.lock").open("a+") as outer, (state/"retention.lock").open("r+") as lock:
        fcntl.flock(outer,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now=time.time()
        subprocess.run(["docker","exec","epic-cnt-archive-worker","ffprobe","-version"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
        data=legacy.signed_post(os.environ["CNT_ARCHIVE_URL"],"cnt",os.environ,json.dumps({"action":"episode_jobs"}))
        windows=pending_windows(data)
        snapshot_at=aware_epoch(data["dependencies"]["snapshotAt"])
        verified=None
        try:
            verified=verified_noon_dates(legacy.signed_post(os.environ["CNT_ARCHIVE_URL"],"cnt",os.environ,json.dumps({"action":"cleanup"})))
        except Exception:
            print("ALERT NOON_VERIFICATION_UNAVAILABLE; preserving all noon footage")
        if verified is None:
            print("ALERT NOON_VERIFICATION_UNAVAILABLE; preserving all noon footage")
        verified=verified or set()
        status["noon_verified_dates"]=len(verified)
        held,ok=legacy.read_holds(state,["episode_hold","daily_hold"],time.time(),600)
        if not ok: raise ValueError("Stale/missing holds; refusing cleanup")
        journal=state/"dependencies"
        if not journal.is_dir() or journal.is_symlink():
            raise ValueError("Missing or invalid dependency journal")
        for p in journal.glob("*.json"):
            if p.is_symlink(): raise ValueError("Symlink dependency")
            d=json.loads(p.read_text())
            if d.get("channel")!="cnt": raise ValueError("Wrong dependency channel")
            a,b=d["start"],d["end"]
            if type(a) not in (int,float) or type(b) not in (int,float) or not math.isfinite(a) or not math.isfinite(b) or b<=a: raise ValueError("Invalid local window")
            if d.get("status")!="confirmed" or not d.get("videoId") or not d.get("evidence"):
                windows.append((a,b))
        files=sorted(p for p in scan.glob("live-*.ts") if p.is_file() and not p.is_symlink())
        starts={p:legacy.start_epoch(p.name) for p in files}
        newest=max((v for v in starts.values() if v is not None),default=None)
        for p,start in starts.items():
            st=p.lstat()
            if not stat.S_ISREG(st.st_mode) or start is None or segment_id(p.name) is None or start==newest or p.name in held or segment_id(p.name) in held or now-st.st_mtime<max(MIN_AGE,min_age_hours*3600):
                status["protected_count"]+=1;continue
            try:
                length=float(subprocess.check_output(["docker","exec","epic-cnt-archive-worker","ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0","/cnt-archive/rolling/"+p.name],timeout=20,stderr=subprocess.DEVNULL))
            except Exception:
                status["protected_count"]+=1;continue
            if not 0<length<7200 or not eligible(start,start+length,st.st_mtime,now,False,False,windows,verified,min_age_hours*3600):
                status["protected_count"]+=1;continue
            # Recheck authenticated discovery if inventory has taken long.
            # Never infer safety from an old/capped dependency response.
            if apply:
                if time.time()-snapshot_at>=90:
                    data=legacy.signed_post(os.environ["CNT_ARCHIVE_URL"],"cnt",os.environ,json.dumps({"action":"episode_jobs"}))
                    snapshot_at=aware_epoch(data["dependencies"]["snapshotAt"])
                remote=pending_windows(data)
                latest_held,holds_ok=legacy.read_holds(state,["episode_hold","daily_hold"],time.time(),600)
                if not holds_ok:
                    raise ValueError("Stale/missing holds during cleanup")
                if not eligible(start,start+length,st.st_mtime,now,False,p.name in latest_held or segment_id(p.name) in latest_held,windows+remote,verified,min_age_hours*3600):
                    status["protected_count"]+=1;continue
            if file_identity(p.lstat()) != file_identity(st):
                status["protected_count"]+=1;print("KEEP changed_since_scan",p.name);continue
            status["eligible_count"] += 1
            status["eligible_bytes"] += st.st_size
            print("ELIGIBLE",p.name,st.st_size)
            if apply:
                p.unlink()
                status["deleted_count"] += 1
                status["deleted_bytes"] += st.st_size
                print("DELETED",p.name,st.st_size)
        status["pending_windows"]=len(windows)
    except Exception as exc:
        # Do not log network response bodies or credentials.
        status["error"]=type(exc).__name__
        print("ALERT CLEANUP_ABORTED",status["error"])
    status["last_run"]=datetime.datetime.now(datetime.timezone.utc).isoformat()
    status["disk_free_bytes"]=shutil.disk_usage(scan).free
    status["disk_free_mb"]=status["disk_free_bytes"]//1048576
    status["disk_state"]=disk_state(status["disk_free_mb"])
    if status["disk_state"]=="critical":
        print("ALERT DISK_EMERGENCY_INSUFFICIENT; protected files not deleted")
    elif status["disk_state"]=="warning":
        print("ALERT DISK_LOW")
    if apply:
        import tempfile
        with tempfile.NamedTemporaryFile(mode="w",dir=state,prefix=".cleanup-status.",delete=False) as tmp:
            json.dump(status,tmp);tmp.flush();os.fsync(tmp.fileno())
        os.replace(tmp.name,state/"cleanup-status.json")
    print(json.dumps(status))
    return 1 if status["error"] else 0
if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--min-age-hours", type=int, choices=(3, 24), default=3)
    parser.add_argument("--disk-watch", action="store_true", help="Cleanup only when free disk is below 5000 MB")
    args = parser.parse_args()
    if args.test:
        if args.apply or args.disk_watch:
            parser.error("--test cannot be combined with operational flags")
        assert eligible(0,600,600,20000,False,False,[])
        assert not eligible(0,600,600,20000,False,False,[(599,700)])
        assert not eligible(0,600,600,20000,True,False,[])
        assert not eligible(0,600,600,20000,False,True,[])
        assert not eligible(0,600,600,1000,False,False,[])
        for value in ({},{"ok":True,"dependencies":{"complete":False}}):
            try: pending_windows(value)
            except ValueError: pass
            else: raise AssertionError("Incomplete snapshot accepted")
        print("CNT retention safety tests passed")
    else: sys.exit(run(args.apply, args.min_age_hours, args.disk_watch))

