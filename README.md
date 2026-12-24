# hc2 — one HC daemon, one protocol, every node

> **Moved:** the HC/2 daemon and protocol are developed in the unified repo **[gamai-io/gama-cua](https://github.com/gamai-io/gama-cua)** (`hc2d.py`, `PROTOCOL.md` = gama-cua/1). This repository remains for the v0.1.0 tag/history.

[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Today the fleet runs **four different HC implementations** (Linux python, Windows python 7120, Windows
python win, Windows PowerShell) with 42–103 commands each and different semantics: the same client call
does not behave the same on two machines, and `ok:true` sometimes means "the call was accepted", not
"the action happened".

`hc2` fixes that with three files:

| file | what it is |
|---|---|
| `HC2_SPEC.md` | protocol, guarantees (G1–G7), canonical command surface, migration plan |
| `hc2d.py` | reference daemon: one file, Linux + Windows, same semantics, backend stated in every reply |
| `conformance.py` | tests any daemon against the contract and prints PASS/FAIL per rule |

Start here: [QUICKSTART.md](QUICKSTART.md) — daemon, token, first call, self-check.

## The three rules that matter

1. **No `ok:true` without proof.** Every visual action compares the screenshot hash before and after.
   If nothing changed: `ok:false`, `meta.changed:false`, `meta.why:"no_visual_change"`.
2. **Coordinates are always in screenshot space.** The daemon reports DPI (`captured`, `physical`,
   `scale`) and scales mouse coordinates itself. This was the real cause of "clicks do nothing" — a
   1536×864 capture against a 1920×1080 desktop.
3. **A wedged command must not wedge the node.** Every command runs in a thread with a per-command
   timeout; the daemon returns `{"ok":false,"err":"timeout"}` and stays alive.

## Run

```bash
python3 hc2d.py --port 7100 --bind 0.0.0.0
python3 conformance.py --host 127.0.0.1 --port 7100
```

Reference result on Linux (X11 backend, 46 OCR boxes, audit on):

```
PASS hello bez tokena · PASS auth · PASS observe sha · PASS dpi.scale · PASS windows
PASS changed=false ⇒ ok=false · PASS unknown command · PASS <5 s · PASS audit
SKOR: 10/10 (100%)
```

## Status

v0.1 — Linux backend complete (screenshot, OCR, windows, find, click, type, key, verify, fs, proc,
audit, timeouts, DPI). Windows backend implemented (Win32 SendInput + UIA window enumeration +
in-process RapidOCR) and being validated node by node. Migration: contabo → oracle → kuca → podrum,
old daemons stay as fallback for 30 days.

MIT.

## Migration log

| node | date | result |
|---|---|---|
| linux-node-a (Linux, X11) | 2026-12-02 | **migrated** — `hc2d` on :7100, v1 adapter keeps old clients working, conformance 10/10 |
| oracle (Linux, X11) | 2026-12-02 | **migrated** — conformance 10/10, 6 windows detected |
| linux-node-b (Linux, :1) | 2026-12-02 | **migrated** — needed `User=renato` + `XAUTHORITY` (root can't open :1), then 10/10 |
| kuća (Windows) | 2026-12-02 | **hc2d v2 runs on :7110** (10/10 conformance, DPI 1.25, OCR 31 boxes). The old v8 on :7100 was stopped during the switch and could not be restarted remotely (hc2d has no shell by design) → fleet alias `kuca2` points to :7110 until a human runs one command on the machine |
| podrum (Windows win) | pending | daemon currently in session 0; needs an interactive-session restart first |

Old daemon stayed installed; rollback is `systemctl disable --now hc2d && systemctl start gama-hc`.

## Recovery hardening (v0.1.1)

Two additions after a live incident (a port switch left a node without its main listener):

- **`bind_retry`** — up to 10 attempts over ~15 s, so `TIME_WAIT` after a restart cannot kill the daemon.
- **`run` with an allowlist** — the daemon can restart *itself* (or a whitelisted script) without a shell.
  Default policy: only `python*` + a path ending in `hc2d.py`; anything else is refused
  (`{"ok":false,"err":"run not allowed"}`). `HC2_RUN_ALLOW="prefix1|prefix2"` extends it explicitly.

Verified on contabo: `run curl x` → refused; `run python3 ~/hc2/hc2d.py --port 7161` → started (listening).

## Prove it on your machine

```bash
python3 hc2_selfcheck.py            # 9 checks, ~2 s
python3 hc2_selfcheck.py --json     # one JSON line for CI
```

It starts a temporary daemon on a free port with its own token, runs read-only checks
(`hello`, `caps`, `windows`, `observe`, auth refusal, unknown command), and stops it again.
It never sends `type`, `tap`, `key` or `scroll`, so it cannot disturb the desktop that is
already open. Exit code 0 only when all checks pass.

Measured on two hosts: Contabo (Xvfb :1) 9/9 in 1,586 ms; linux3 (X11 :1) 9/9 in 1,826 ms.
