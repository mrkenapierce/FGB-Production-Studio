#!/usr/bin/env python3
"""CNT rolling-buffer cleanup: complete remote dependencies plus durable local holds."""
import datetime, fcntl, importlib.util, json, os, pathlib, shutil, subprocess, sys, time
ROOT = pathlib.Path("/srv/cnt-archive")
def pending_windows(data):
    dep = data.get("dependencies", {})
    if data.get("ok") is not True or dep.get("complete") is not True or dep.get("nextCursor") is not None:
        raise ValueError("Incomplete dependency inventory; refusing cleanup")
    stamp = datetime.datetime.fromisoformat(dep["snapshotAt"].replace("Z","+00:00")).timestamp()
    if not -60 <= time.time()-stamp < 120:
        raise ValueError("Stale dependency snapshot")
    windows=[]
    for d in dep["items"]:
        a=datetime.datetime.fromisoformat(d["windowStart"].replace("Z","+00:00")).timestamp()
        b=datetime.datetime.fromisoformat(d["windowEnd"].replace("Z","+00:00")).timestamp()
        if b <= a: raise ValueError("Invalid dependency window")
        # Retain every returned dependency, including failed/disabled episodes.
        windows.append((a,b))
    return windows
def eligible(start,end,mtime,now,newest,held,windows):
    return (not newest and not held and now-max(end,mtime)>=10800
            and not any(a<end and b>start for a,b in windows))
from zoneinfo import ZoneInfo
import argparse, stat, math

def identity(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size,
            st.st_mtime_ns, st.st_ctime_ns, st.st_uid, st.st_gid)

def noon(start,end):
    local=datetime.datetime.fromtimestamp(start,ZoneInfo("America/Chicago"))
    midday=local.replace(hour=12,minute=0,second=0,microsecond=0).timestamp()
    return start < midday+3600 and end > midday

def run(apply,hours):
    spec=importlib.util.spec_from_file_location("legacy","/opt/epic-archive-cleanup/archive-cleanup.py")
    legacy=importlib.util.module_from_spec(spec);spec.loader.exec_module(legacy)
    state=ROOT/"state"; scan=ROOT/"rolling"
    for directory in (ROOT,scan,state,state/"dependencies"):
        if directory.resolve(strict=True)!=directory or not directory.is_dir():
            raise ValueError("Unsafe archive directory")
    status={"channel":"cnt","mode":"apply" if apply else "preview","hours":hours,"before":shutil.disk_usage(ROOT).free,"eligible":[],"protected":[],"deleted_count":0,"deleted_bytes":0,"protected_count":0,"error":None}
    try:
      with (state/"cleanup.lock").open("a+") as outer, (state/"retention.lock").open("r+") as lock:
        fcntl.flock(outer,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fcntl.flock(lock,fcntl.LOCK_EX)
        now=time.time()
        subprocess.run(["docker","exec","epic-cnt-archive-worker","ffprobe","-version"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
        data=legacy.signed_post(os.environ["CNT_ARCHIVE_URL"],"cnt",os.environ,json.dumps({"action":"episode_jobs"}))
        windows=pending_windows(data)
        held,ok=legacy.read_holds(state,["episode_hold","daily_hold"],now,600)
        if not ok: raise ValueError("Stale/missing holds; refusing cleanup")
        for p in (state/"dependencies").glob("*.json"):
            if p.is_symlink(): raise ValueError("Symlink dependency")
            d=json.loads(p.read_text())
            if d.get("channel")!="cnt": raise ValueError("Wrong dependency channel")
            if d.get("status")!="confirmed":
                a,b=d["start"],d["end"]
                if not isinstance(a,(int,float)) or not isinstance(b,(int,float)) or not math.isfinite(a) or not math.isfinite(b) or b<=a: raise ValueError("Invalid local window")
                windows.append((a,b))
        files=[p for p in scan.glob("live-*.ts") if p.is_file() and not p.is_symlink()]
        starts={p:legacy.start_epoch(p.name) for p in files}
        newest=max((v for v in starts.values() if v is not None),default=None)
        for p,start in starts.items():
            st=p.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or start is None or start==newest or p.name in held or now-st.st_mtime<=hours*3600:
                status["protected"].append(p.name);status["protected_count"]+=1;continue
            try:
                length=float(subprocess.check_output(["docker","exec","epic-cnt-archive-worker","ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0","/cnt-archive/rolling/"+p.name],timeout=20,stderr=subprocess.DEVNULL))
            except Exception:
                status["protected"].append(p.name);status["protected_count"]+=1;continue
            if not 0<length<7200 or noon(start,start+length) or now-start-length<=hours*3600 or not eligible(start,start+length,st.st_mtime,now,False,False,windows):
                status["protected"].append(p.name);status["protected_count"]+=1;continue
            status["eligible"].append(p.name)
            if not apply: continue
            if time.time()-now>=45: raise ValueError("Refresh inventory on next run")
            pending_windows(data)
            if identity(p.lstat())!=identity(st): raise ValueError("File changed during cleanup")
            p.unlink()
            status["deleted_count"]+=1;status["deleted_bytes"]+=st.st_size
        status["pending_windows"]=len(windows)
    except Exception as exc:
        status["error"]=type(exc).__name__+": "+str(exc)[:200]
    status["last_run"]=datetime.datetime.now(datetime.timezone.utc).isoformat()
    status["after"]=shutil.disk_usage(ROOT).free
    status["disk_free_mb"]=int(shutil.disk_usage(ROOT).free/1048576)
    tmp=state/"cleanup-v2-status.json.tmp"
    tmp.write_text(json.dumps(status));os.replace(tmp,state/"cleanup-v2-status.json")
    print(json.dumps(status))
    return 1 if status["error"] else 0

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--hours",type=int,choices=(3,24),default=24)
    args=parser.parse_args()
    sys.exit(run(args.apply,args.hours))
