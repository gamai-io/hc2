#!/usr/bin/env python3
"""hc2d — HC/2 daemon. Jedan fajl, Linux + Windows, ista semantika.

Protokol: JSON lines preko TCP; vidi HC2_SPEC.md.
Pokretanje:  python3 hc2d.py --port 7100 [--bind 0.0.0.0] [--shadow]
"""
import argparse
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
import threading
import time

IS_WIN = platform.system().lower().startswith("win")
SHOT = os.path.join((os.environ.get("TEMP") or "/tmp") if IS_WIN else "/tmp", "hc2_shot.png")
AUDIT = os.path.join(os.environ.get("LOCALAPPDATA", "/var/log/gama") if IS_WIN else "/var/log/gama",
                     "hc2_audit.jsonl")
HEAVY = ("shell", "run", "ocr", "uia", "screenshot", "observe", "job")
ACTIONS = ("click", "type", "key", "scroll", "drag", "window")

TOKEN = ""
for p in (os.environ.get("HC2_TOKEN_FILE"), os.path.expanduser("~/.gama_hc_token"),
          "/root/.gama_hc_token", r"C:\gama\hc-zig.token"):
    if p and os.path.exists(p):
        try:
            TOKEN = open(p, encoding="utf-8", errors="ignore").read().strip()
            if TOKEN:
                break
        except Exception:
            pass


# ---------------------------------------------------------------- audit
def audit(rec):
    try:
        os.makedirs(os.path.dirname(AUDIT), exist_ok=True)
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- helpers
def sh(cmd, t=20):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=t)
        return (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return "err: %s" % str(e)[:120]


def ps(script, t=20):
    if not IS_WIN:
        return "err: ps only on windows"
    b = __import__("base64").b64encode(script.encode("utf-16le")).decode()
    return sh('powershell -NoProfile -NonInteractive -EncodedCommand %s' % b, t)


# ---------------------------------------------------------------- perception
def screenshot():
    if IS_WIN:
        ps("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
           "$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds;"
           "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
           "$g=[System.Drawing.Graphics]::FromImage($bmp);$g.CopyFromScreen(0,0,0,0,$bmp.Size);"
           "$bmp.Save('%s',[System.Drawing.Imaging.ImageFormat]::Png)" % SHOT, 20)
    else:
        disp = os.environ.get("DISPLAY", ":1")
        os.environ["DISPLAY"] = disp
        try:
            import mss
            with mss.mss() as sct:
                sct.shot(mon=-1, output=SHOT)
        except Exception:
            sh("DISPLAY=%s scrot -o %s 2>/dev/null || DISPLAY=%s import -window root %s" % (disp, SHOT, disp, SHOT), 20)
    return os.path.exists(SHOT) and os.path.getsize(SHOT) > 100


def shot_sha():
    try:
        with open(SHOT, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except Exception:
        return ""


def dpi():
    if IS_WIN:
        try:
            import ctypes
            u = ctypes.windll.user32
            try:
                u.SetProcessDPIAware()
            except Exception:
                pass
            pw, ph = int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
        except Exception:
            pw = ph = 0
    else:
        o = sh("xdpyinfo 2>/dev/null | grep dimensions", 5)
        pw = ph = 0
        try:
            parts = [p for p in o.split() if "x" in p][0].split("x")
            pw, ph = int(parts[0]), int(parts[1])
        except Exception:
            pass
    cw = ch = 0
    try:
        from PIL import Image
        with Image.open(SHOT) as im:
            cw, ch = im.size
    except Exception:
        pass
    sx = round(pw / cw, 3) if (cw and pw) else 1.0
    sy = round(ph / ch, 3) if (ch and ph) else 1.0
    return {"captured": [cw, ch], "physical": [pw, ph], "scale": [sx, sy]}


_OCR = None
_OCR_LOCK = threading.Lock()


def ocr_boxes():
    global _OCR
    if not shot_sha():
        screenshot()
    if IS_WIN:
        with _OCR_LOCK:
            try:
                if _OCR is None:
                    from rapidocr_onnxruntime import RapidOCR
                    _OCR = RapidOCR()
                r, _ = _OCR(SHOT)
            except Exception as e:
                return None, str(e)[:120]
            out = []
            for it in (r or []):
                try:
                    pts, txt = it[0], it[1]
                    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
                    out.append({"text": txt, "x": int(min(xs)), "y": int(min(ys)),
                                "w": int(max(xs) - min(xs)), "h": int(max(ys) - min(ys))})
                except Exception:
                    continue
            return out, ""
    # linux: tesseract tsv
    o = sh("tesseract %s stdout -l eng --psm 6 tsv 2>/dev/null" % SHOT, 40)
    boxes = []
    for line in o.splitlines()[1:]:
        p = line.split("\t")
        if len(p) >= 12 and p[11].strip():
            try:
                boxes.append({"text": p[11], "x": int(p[6]), "y": int(p[7]),
                              "w": int(p[8]), "h": int(p[9])})
            except Exception:
                continue
    return boxes, ""


def windows_list():
    if IS_WIN:
        out = ps("Get-Process | Where-Object { $_.MainWindowHandle -ne 0 } | "
                 "Select-Object Id,MainWindowTitle,MainWindowHandle | ConvertTo-Json -Compress", 25)
        try:
            _raw = out.strip()
            _i, _j = _raw.find("["), _raw.rfind("]")
            if _i >= 0 and _j > _i:
                _raw = _raw[_i:_j + 1]
            data = json.loads(_raw or "[]")
            if isinstance(data, dict):
                data = [data]
            return [{"hwnd": int(x.get("MainWindowHandle") or 0), "pid": int(x.get("Id") or 0),
                     "title": (x.get("MainWindowTitle") or "")} for x in data if x.get("MainWindowTitle")]
        except Exception:
            return []
    out = sh("DISPLAY=%s wmctrl -l -p 2>/dev/null" % os.environ.get("DISPLAY", ":1"), 10)
    res = []
    for line in out.splitlines():
        p = line.split(None, 4)
        if len(p) >= 5:
            try:
                res.append({"hwnd": int(p[0], 16), "pid": int(p[2]), "title": p[4]})
            except Exception:
                continue
    return res


# ---------------------------------------------------------------- actions
def do_click(x, y):
    if IS_WIN:
        ps("Add-Type -MemberDefinition '[DllImport(\"user32.dll\")]public static extern void mouse_event(uint f,uint x,uint y,uint d,int e);"
           "[DllImport(\"user32.dll\")]public static extern bool SetCursorPos(int x,int y);' -Name M -Namespace W;"
           "[W.M]::SetCursorPos(%d,%d); [W.M]::mouse_event(2,0,0,0,0); [W.M]::mouse_event(4,0,0,0,0)" % (int(x), int(y)), 15)
        return True
    sh("DISPLAY=%s xdotool mousemove %d %d click 1" % (os.environ.get("DISPLAY", ":1"), int(x), int(y)), 10)
    return True


def do_type(text):
    if IS_WIN:
        b = __import__("base64").b64encode(text.encode("utf-16le")).decode()
        ps("$t=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('%s'));"
           "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait($t)" % b, 20)
        return True
    b = __import__("base64").b64encode(text.encode()).decode()
    sh("DISPLAY=%s xdotool type --delay 8 \"$(echo %s | base64 -d)\"" % (os.environ.get("DISPLAY", ":1"), b), 20)
    return True


def do_key(combo):
    if IS_WIN:
        mapping = {"enter": "{ENTER}", "esc": "{ESC}", "tab": "{TAB}", "win": "^{ESC}"}
        ps("Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('%s')"
           % mapping.get(combo.lower(), combo), 15)
        return True
    sh("DISPLAY=%s xdotool key %s" % (os.environ.get("DISPLAY", ":1"), combo), 10)
    return True


# ---------------------------------------------------------------- commands
RUN_ALLOW = [x.strip() for x in os.environ.get("HC2_RUN_ALLOW", "").split("|") if x.strip()]


def cmd_run(a):
    argv = a.get("argv") or []
    if isinstance(argv, str):
        argv = argv.split()
    if not argv:
        return {"ok": False, "err": "argv required"}
    line = " ".join(argv)
    # dozvoljeno: (a) eksplicitna allowlist iz env, ili (b) pokretanje samog hc2d.py
    _py = os.path.basename(str(argv[0])).lower() if argv else ""
    _default_ok = (len(argv) >= 2 and (_py.startswith("python") or _py.endswith(("python.exe", "pythonw.exe")))
                   and str(argv[1]).lower().endswith("hc2d.py"))
    if not ((RUN_ALLOW and any(line.startswith(p) for p in RUN_ALLOW)) or (not RUN_ALLOW and _default_ok)):
        return {"ok": False, "err": "run not allowed", "why": "allowlist", "line": line[:80]}
    try:
        det = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=(not IS_WIN), close_fds=True)
        return {"ok": True, "data": {"pid": det.pid, "line": line[:80]}}
    except Exception as e:
        return {"ok": False, "err": str(e)[:120]}

def cmd_hello(a):
    d = dpi()
    return {"ok": True, "data": {"daemon": "hc2d", "v": 2, "os": platform.system(), "backend": backend_name(),
                                 "host": socket.gethostname(), "dpi": d, "token_required": bool(TOKEN)}}


def backend_name():
    return "uia+win32" if IS_WIN else "x11"


CAPS = ["hello", "ping", "caps", "observe", "screenshot", "ocr", "windows", "find",
        "click", "type", "key", "verify", "receipt", "fs_read", "fs_ls", "fs_sha", "proc_top", "run"]


def cmd_caps(a):
    return {"ok": True, "data": {"caps": CAPS, "backend": backend_name(), "v": 2}}


def cmd_observe(a):
    if not screenshot():
        return {"ok": False, "err": "screenshot failed"}
    d = dpi()
    boxes, err = ocr_boxes()
    return {"ok": True, "data": {"sha": shot_sha(), "size": os.path.getsize(SHOT), "dpi": d,
                                 "windows": windows_list()[:20], "ocr": (boxes or [])[:60],
                                 "ocr_err": err or None}}


def cmd_find(a):
    needle = (a.get("text") or "").strip().lower()
    if not needle:
        return {"ok": False, "err": "text required"}
    if not screenshot():
        return {"ok": False, "err": "screenshot failed"}
    boxes, err = ocr_boxes()
    for b in (boxes or []):
        if needle in (b.get("text") or "").lower():
            return {"ok": True, "data": {"box": b, "sha": shot_sha()}}
    return {"ok": False, "err": "not found", "why": "no_match", "ocr_err": err}


def _act(fn, *args):
    """Izvrši akciju i izračunaj changed (sha prije/poslije)."""
    if not screenshot():
        return {"ok": False, "err": "screenshot failed"}
    h0 = shot_sha()
    fn(*args)
    time.sleep(0.35)
    screenshot()
    h1 = shot_sha()
    changed = bool(h0 and h1 and h0 != h1)
    if not changed:
        return {"ok": False, "err": "no visual change", "changed": False, "why": "no_visual_change",
                "before": h0[:16], "after": h1[:16]}
    return {"ok": True, "changed": True, "before": h0[:16], "after": h1[:16]}


def cmd_click(a):
    d = dpi()
    tgt = a.get("target") or {}
    x, y = tgt.get("x"), tgt.get("y")
    if x is None and tgt.get("text"):
        r = cmd_find({"text": tgt["text"]})
        if not r.get("ok"):
            return r
        b = r["data"]["box"]
        x, y = b["x"] + b["w"] / 2, b["y"] + b["h"] / 2
    if x is None:
        return {"ok": False, "err": "target required (x,y or text)"}
    sx, sy = d["scale"]
    return _act(do_click, x * sx, y * sy)


def cmd_type(a):
    t = a.get("text") or ""
    if not t:
        return {"ok": False, "err": "text required"}
    return _act(do_type, t)


def cmd_key(a):
    c = a.get("combo") or ""
    if not c:
        return {"ok": False, "err": "combo required"}
    return _act(do_key, c)


def cmd_verify(a):
    exp = a.get("expect") or {}
    if exp.get("sha"):
        screenshot()
        ok = shot_sha().startswith(exp["sha"][:16])
        return {"ok": ok, "changed": None, "why": None if ok else "sha_mismatch"}
    if exp.get("text"):
        r = cmd_find({"text": exp["text"]})
        return {"ok": bool(r.get("ok")), "changed": None, "why": None if r.get("ok") else "text_absent"}
    return {"ok": True, "changed": None, "why": "nothing_to_verify"}


def cmd_screenshot(a):
    ok = screenshot()
    return {"ok": ok, "data": {"sha": shot_sha(), "path": SHOT, "size": os.path.getsize(SHOT) if ok else 0}}


def cmd_ocr(a):
    boxes, err = ocr_boxes()
    if boxes is None:
        return {"ok": False, "err": err}
    return {"ok": True, "data": {"boxes": boxes}}


def cmd_windows(a):
    return {"ok": True, "data": {"windows": windows_list()}}


DENY = ("/root/.ssh", "/root/.secrets", "/etc/shadow", "/root/.gama_api_keys", "/root/.gama_hc_token")


def cmd_fs_read(a):
    p = a.get("path") or ""
    if any(d in p for d in DENY):
        return {"ok": False, "err": "denied", "why": "path_denied"}
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return {"ok": True, "data": {"lines": f.read().splitlines()[:a.get("limit", 200)]}}
    except Exception as e:
        return {"ok": False, "err": str(e)[:120]}


def cmd_fs_ls(a):
    p = a.get("path") or "."
    try:
        return {"ok": True, "data": {"entries": sorted(os.listdir(p))[:200]}}
    except Exception as e:
        return {"ok": False, "err": str(e)[:120]}


def cmd_fs_sha(a):
    p = a.get("path") or ""
    if any(d in p for d in DENY):
        return {"ok": False, "err": "denied"}
    try:
        with open(p, "rb") as f:
            return {"ok": True, "data": {"sha256": hashlib.sha256(f.read()).hexdigest()}}
    except Exception as e:
        return {"ok": False, "err": str(e)[:120]}


def cmd_proc_top(a):
    if IS_WIN:
        out = ps("Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 10 "
                 "Name,Id,@{n='MB';e={[int]($_.WorkingSet64/1MB)}} | ConvertTo-Json -Compress", 20)
        try:
            return {"ok": True, "data": {"top": json.loads(out)}}
        except Exception:
            return {"ok": False, "err": "parse"}
    out = sh("ps -eo pid,comm,rss --sort=-rss | head -11", 10)
    return {"ok": True, "data": {"raw": out}}


COMMANDS = {
    "hello": cmd_hello, "ping": lambda a: {"ok": True, "data": {"pong": True}},
    "caps": cmd_caps, "observe": cmd_observe, "find": cmd_find, "click": cmd_click,
    "type": cmd_type, "key": cmd_key, "verify": cmd_verify, "screenshot": cmd_screenshot,
    "ocr": cmd_ocr, "windows": cmd_windows, "fs_read": cmd_fs_read, "fs_ls": cmd_fs_ls,
    "fs_sha": cmd_fs_sha, "proc_top": cmd_proc_top, "run": cmd_run,
}
OPEN = ("hello", "ping", "caps")


def handle(msg):
    cmd = (msg.get("cmd") or "").strip()
    fn = COMMANDS.get(cmd)
    if not fn:
        return {"ok": False, "err": "unknown command", "data": {"cmd": cmd}}
    args = msg.get("args") or {}
    if TOKEN and cmd not in OPEN and (msg.get("tok") or "") != TOKEN:
        return {"ok": False, "err": "token", "why": "auth"}
    timeout = 120 if cmd.startswith(HEAVY) else 20
    box = {}

    def run():
        try:
            box["r"] = fn(args)
        except Exception as e:
            box["r"] = {"ok": False, "err": str(e)[:150]}

    t = threading.Thread(target=run, daemon=True)
    t0 = time.time()
    t.start()
    t.join(timeout)
    ms = int((time.time() - t0) * 1000)
    if t.is_alive():
        return {"ok": False, "err": "timeout", "meta": {"ms": ms}}
    r = box.get("r") or {"ok": False, "err": "no result"}
    r.setdefault("meta", {})["ms"] = ms
    r["meta"].setdefault("backend", backend_name())
    if "changed" in r:
        r["meta"]["changed"] = r.pop("changed")
    if r.get("why"):
        r["meta"]["why"] = r.get("why")
    return r



# ---------------------------------------------------------------- v1 adapter
V1_MAP = {
    "who": ("hello", {}), "capabilities": ("caps", {}), "caps": ("caps", {}),
    "screenshot": ("screenshot", {}), "shot_meta": ("screenshot", {}),
    "ocr": ("ocr", {}), "ocr_win": ("ocr", {}), "windows": ("windows", {}), "winlist": ("windows", {}),
    "size": ("hello", {}), "proc_top": ("proc_top", {}),
}


def v1_parse(line):
    """'tap 10 20' -> ('click', {'target':{'x':10,'y':20}})"""
    parts = (line or "").strip().split()
    if not parts:
        return None, {}
    head = parts[0].lower()
    rest = parts[1:]
    if head in V1_MAP:
        return V1_MAP[head]
    if head in ("tap", "click") and len(rest) >= 2:
        try:
            return "click", {"target": {"x": float(rest[0]), "y": float(rest[1])}}
        except Exception:
            return None, {}
    if head in ("type", "type_into"):
        return "type", {"text": " ".join(rest)}
    if head in ("key", "key_combo"):
        return "key", {"combo": " ".join(rest)}
    if head in ("click_text", "smartclick"):
        return "click", {"target": {"text": " ".join(rest)}}
    if head in ("find", "uia_find"):
        return "find", {"text": " ".join(rest)}
    if head in ("file_read", "file_tail") and rest:
        return "fs_read", {"path": rest[0]}
    if head in ("file_ls", "ls"):
        return "fs_ls", {"path": rest[0] if rest else "."}
    if head in ("file_sha", "file_stat") and rest:
        return "fs_sha", {"path": rest[0]}
    return None, {}


def v1_shape(r, cmdline):
    """Pretvori v2 odgovor u v1 oblik (flat, sa out/err)."""
    d = dict(r.get("data") or {})
    meta = r.get("meta") or {}
    out = {"ok": bool(r.get("ok")), "_ts": round(time.time(), 3)}
    for k, v in d.items():
        out[k] = v
    if "changed" in meta:
        out["changed"] = meta["changed"]
    if meta.get("why"):
        out["why"] = meta["why"]
    if not out["ok"] and r.get("err"):
        out["err"] = r["err"]
    head = (cmdline or "").split()[0] if cmdline else ""
    if head in ("shot_meta", "screenshot") and d.get("path"):
        out["sha256"] = d.get("sha")
    if head == "ocr" and "boxes" in d:
        out["ocr"] = " ".join((b.get("text") or "") for b in (d.get("boxes") or []))[:3000]
    return out


def client(conn, addr):
    try:
        f = conn.makefile("rw", encoding="utf-8", newline="\n")
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                f.write(json.dumps({"ok": False, "err": "bad json"}) + "\n"); f.flush(); continue
            # V1_ADAPTER: stari klijenti šalju {"cmd":"tap 10 20","tok":"..."} bez "v"
            _is_v1 = ("v" not in msg) and isinstance(msg.get("cmd"), str) and "args" not in msg
            if _is_v1:
                _c2, _a2 = v1_parse(msg.get("cmd"))
                if _c2:
                    msg = {"v": 2, "cmd": _c2, "args": _a2, "id": _c2, "tok": msg.get("tok", "")}
            rid = msg.get("id")
            t0 = time.time()
            r = handle(msg)
            if rid:
                r["id"] = rid
            if _is_v1:
                r = v1_shape(r, line)
            audit({"ts": round(t0, 3), "peer": addr[0], "cmd": (msg.get("cmd") or "")[:60],
                   "ok": bool(r.get("ok")), "ms": int((time.time() - t0) * 1000)})
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7100)
    ap.add_argument("--bind", default="0.0.0.0")
    a = ap.parse_args()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # BIND_RETRY_V1: TIME_WAIT poslije restarta ne smije oboriti daemon
    for _try in range(10):
        try:
            s.bind((a.bind, a.port))
            break
        except OSError as e:
            print("bind retry %d: %s" % (_try + 1, str(e)[:60]), flush=True)
            time.sleep(1.5)
    else:
        raise SystemExit("bind failed after retries")
    s.listen(32)
    print("hc2d v2 on %s:%d backend=%s token=%s" % (a.bind, a.port, backend_name(), bool(TOKEN)), flush=True)
    while True:
        try:
            conn, addr = s.accept()
            threading.Thread(target=client, args=(conn, addr), daemon=True).start()
        except Exception:
            continue


if __name__ == "__main__":
    main()
