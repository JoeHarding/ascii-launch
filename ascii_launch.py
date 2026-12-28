#!/usr/bin/env python3
"""ascii-launch demo: a spinning 3D ASCII shape that shatters into particles,
which fly into place to form a program's real first screen.

  ascii_launch.py                       cycle every shape into fastfetch
  ascii_launch.py -s knot               one shape
  ascii_launch.py -s random -- ls -la   any command that prints and exits

The command runs in a hidden pty while the shape spins (which hides its start
time); its output is parsed into a cell grid and used as the particle targets.
Colours come from the current Omarchy theme.

The intro, colour ramp, status line, flight pairing and morph timing follow
omalauncher's LaunchSplash.kt / AsciiArt.kt (MIT, (c) 2026 Simon Schubert and
contributors, https://github.com/SimonSchubert/omalauncher); the extra shapes
and the pty/terminal side are new.
"""
import argparse
import fcntl
import math
import os
import pty
import random
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import tty
import unicodedata

LUM = ".,-~:;=!*#$@"
NOISE = "!@#$%&*+=-:;?/\\|<>{}[]()~^01xo"

# ── theme ────────────────────────────────────────────────────────────────────

DEFAULT_THEME = {
    "accent": "#7fbbb3", "foreground": "#d3c6aa", "bright_foreground": "#f2efdf",
    "muted": "#7a8478", "black": "#4b565c", "red": "#e67e80", "green": "#a7c080",
    "yellow": "#dbbc7f", "blue": "#7fbbb3", "magenta": "#d699b6", "cyan": "#83c092",
    "white": "#d3c6aa",
}


def hex_rgb(h):
    h = h.strip().lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def load_theme():
    t = dict(DEFAULT_THEME)
    try:
        out = subprocess.run(["omarchy-theme-color", "--all"], capture_output=True,
                             text=True, timeout=2).stdout
        for line in out.splitlines():
            if "\t" in line:
                k, v = line.split("\t", 1)
                if v.strip().startswith("#") and len(v.strip()) >= 7:
                    t[k.strip()] = v.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    rgb = {k: hex_rgb(v) for k, v in t.items() if isinstance(v, str) and v.startswith("#")}
    names = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"]
    fallback = {"black": "muted", "white": "foreground"}
    ansi = []
    for n in names:
        ansi.append(rgb.get(n) or rgb.get(fallback.get(n, ""), rgb["foreground"]))
    for n in names:
        ansi.append(rgb.get("bright_" + n) or ansi[names.index(n)])
    rgb["ansi"] = ansi
    # omalauncher's splash ramp: half-muted accent → accent → color5 → foreground
    rgb["ramp"] = [lerp_c(rgb["muted"], rgb["accent"], 0.5), rgb["accent"],
                   rgb.get("color5", lerp_c(rgb["accent"], rgb["foreground"], 0.5)), rgb["foreground"]]
    rgb["scramble"] = rgb["muted"]
    return rgb


def lerp_c(a, b, t):
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t),
            int(a[2] + (b[2] - a[2]) * t))


def gradient(stops, at):
    sc = at * (len(stops) - 1)
    i = min(int(sc), len(stops) - 2)
    return lerp_c(stops[i], stops[i + 1], sc - i)


def scale_c(c, f):
    return (min(255, int(c[0] * f)), min(255, int(c[1] * f)), min(255, int(c[2] * f)))

# ── shapes: lists of (x, y, z, nx, ny, nz), normalised to radius 1 ──────────


def _norm(v):
    l = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) or 1.0
    return (v[0] / l, v[1] / l, v[2] / l)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def tube(curve, t0, t1, nt, r, na, closed=False):
    pts = []
    span = (t1 - t0) / (nt if closed else nt - 1)
    for i in range(nt):
        t = t0 + i * span
        c = curve(t)
        a, b = curve(t - 1e-4), curve(t + 1e-4)
        T = _norm((b[0] - a[0], b[1] - a[1], b[2] - a[2]))
        up = (0, 0, 1) if abs(T[2]) < 0.9 else (1, 0, 0)
        N = _norm(_cross(T, up))
        B = _cross(T, N)
        for j in range(na):
            th = 2 * math.pi * j / na
            ct, st = math.cos(th), math.sin(th)
            n = (ct * N[0] + st * B[0], ct * N[1] + st * B[1], ct * N[2] + st * B[2])
            pts.append((c[0] + r * n[0], c[1] + r * n[1], c[2] + r * n[2]) + n)
    return pts


def shape_donut(m):
    pts, R, r = [], 1.0, 0.45
    nu, nv = int(170 * m), int(70 * m)
    for i in range(nu):
        u = 2 * math.pi * i / nu
        cu, su = math.cos(u), math.sin(u)
        for j in range(nv):
            v = 2 * math.pi * j / nv
            cv, sv = math.cos(v), math.sin(v)
            pts.append(((R + r * cv) * cu, r * sv, (R + r * cv) * su, cv * cu, sv, cv * su))
    return pts


def shape_globe(m):
    """Solid sphere (hides its back) with bright meridians/parallels on a dim surface."""
    pts = []
    nlat, nlon = int(110 * m), int(220 * m)
    for i in range(nlat):
        lat = -math.pi / 2 + math.pi * (i + 0.5) / nlat
        n = max(8, int(nlon * math.cos(lat)))
        for j in range(n):
            lon = 2 * math.pi * j / n
            p = (math.cos(lat) * math.cos(lon), math.sin(lat), math.cos(lat) * math.sin(lon))
            on_par = abs((lat / math.pi * 9) - round(lat / math.pi * 9)) < 0.07
            on_mer = abs((lon / math.pi * 7) - round(lon / math.pi * 7)) < 0.07 / max(0.25, math.cos(lat))
            bias = 0.35 if (on_par or on_mer) else -0.55
            pts.append(p + p + (bias,))
    return pts


def shape_cube(m):
    pts, n = [], int(52 * m)
    for axis in range(3):
        for sgn in (-1, 1):
            for i in range(n):
                for j in range(n):
                    a, b = -1 + 2 * i / (n - 1), -1 + 2 * j / (n - 1)
                    p, nn = [0, 0, 0], [0, 0, 0]
                    p[axis], nn[axis] = sgn, sgn
                    p[(axis + 1) % 3], p[(axis + 2) % 3] = a, b
                    edge = 0.55 if max(abs(a), abs(b)) > 0.93 else 0.0  # bright rims
                    pts.append(tuple(p) + tuple(nn) + (edge,))
    return pts


def shape_knot(m):
    f = lambda t: (math.sin(t) + 2 * math.sin(2 * t), math.cos(t) - 2 * math.cos(2 * t),
                   -math.sin(3 * t))
    return tube(f, 0, 2 * math.pi, int(560 * m), 0.55, int(22 * m), closed=True)


def shape_helix(m):
    pts = []
    for ph in (0, math.pi):
        f = lambda t, ph=ph: (0.55 * math.cos(t + ph), t / (2.2 * math.pi), 0.55 * math.sin(t + ph))
        pts += tube(f, -2.2 * math.pi, 2.2 * math.pi, int(340 * m), 0.14, int(16 * m))
    for k in range(12):
        t = -2.2 * math.pi + (k + 0.5) * 4.4 * math.pi / 12
        a = (0.55 * math.cos(t), t / (2.2 * math.pi), 0.55 * math.sin(t))
        b = (-a[0], a[1], -a[2])
        f = lambda s, a=a, b=b: (a[0] + (b[0] - a[0]) * s, a[1], a[2] + (b[2] - a[2]) * s)
        pts += tube(f, 0, 1, int(26 * m), 0.06, 8)
    return pts


def shape_mobius(m):
    pts = []
    nu, nv = int(260 * m), int(46 * m)

    def f(u, v):
        w = 1 + 0.5 * v * math.cos(u / 2)
        return (w * math.cos(u), 0.5 * v * math.sin(u / 2), w * math.sin(u))
    for i in range(nu):
        u = 2 * math.pi * i / nu
        for j in range(nv):
            v = -1 + 2 * j / (nv - 1)
            p = f(u, v)
            a, b = f(u + 1e-4, v), f(u, v + 1e-4)
            n = _norm(_cross((a[0] - p[0], a[1] - p[1], a[2] - p[2]),
                             (b[0] - p[0], b[1] - p[1], b[2] - p[2])))
            pts.append(p + n)
    return pts


def shape_gyro(m):
    pts = []
    for R, plane in ((1.0, 0), (0.82, 1), (0.64, 2)):
        def f(t, R=R, plane=plane):
            c, s = R * math.cos(t), R * math.sin(t)
            return ((c, s, 0), (c, 0, s), (0, c, s))[plane]
        pts += tube(f, 0, 2 * math.pi, int(300 * m * R), 0.075, int(14 * m), closed=True)
    # core
    for i in range(int(40 * m)):
        for j in range(int(20 * m)):
            a, b = 2 * math.pi * i / int(40 * m), math.pi * (j + 0.5) / int(20 * m)
            p = (0.22 * math.sin(b) * math.cos(a), 0.22 * math.cos(b), 0.22 * math.sin(b) * math.sin(a))
            pts.append(p + _norm(p))
    return pts


# name: (builder, two_sided, spin speeds (rx, ry, rz) rad/s, initial angles)
SHAPES = {
    "donut":  (shape_donut,  False, (1.7, 0.0, 0.9), (0.6, 0, 0)),
    "globe":  (shape_globe,  False,  (0.0, 1.6, 0.0), (0.35, 0, 0.25)),
    "cube":   (shape_cube,   False, (1.1, 1.5, 0.4), (0.5, 0.6, 0)),
    "knot":   (shape_knot,   False, (0.8, 1.3, 0.5), (0, 0, 0)),
    "helix":  (shape_helix,  False, (0.0, 2.2, 0.0), (0.15, 0, 0.35)),
    "mobius": (shape_mobius, True,  (1.0, 1.4, 0.0), (0.9, 0, 0)),
    "gyro":   (shape_gyro,   False, (1.5, 1.1, 0.7), (0.3, 0.2, 0)),
    "ripples": (None, False, (0, 0, 0), (0, 0, 0)),  # 2D, fills the screen (render_ripples)
}


def build_shape(name, m):
    builder, two_sided, spin, init = SHAPES[name]
    pts = builder(m)
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    cz = sum(p[2] for p in pts) / len(pts)
    rmax = max(math.sqrt((p[0] - cx) ** 2 + (p[1] - cy) ** 2 + (p[2] - cz) ** 2) for p in pts)
    cols = [[], [], [], [], [], [], []]
    for p in pts:
        cols[0].append((p[0] - cx) / rmax)
        cols[1].append((p[1] - cy) / rmax)
        cols[2].append((p[2] - cz) / rmax)
        cols[3].append(p[3])
        cols[4].append(p[4])
        cols[5].append(p[5])
        cols[6].append(p[6] if len(p) > 6 else 0.0)  # per-point brightness bias
    return cols, two_sided, spin, init

# ── renderer ─────────────────────────────────────────────────────────────────


def rot_matrix(a, b, c):
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    # R = Rz(c) . Ry(b) . Rx(a)
    return ((cc * cb, cc * sb * sa - sc * ca, cc * sb * ca + sc * sa),
            (sc * cb, sc * sb * sa + cc * ca, sc * sb * ca - cc * sa),
            (-sb, cb * sa, cb * ca))


LIGHT = _norm((-0.4, 0.8, -1.0))  # world space; viewer looks down +z


def render_shape(shape, W, H, angles, scale, theme):
    """Return {(x, y): (char, rgb)} for one frame."""
    (X, Y, Z, NX, NY, NZ, BIAS), two_sided, _, _ = shape
    R = rot_matrix(*angles)
    # light into object space: R^T L
    lx = R[0][0] * LIGHT[0] + R[1][0] * LIGHT[1] + R[2][0] * LIGHT[2]
    ly = R[0][1] * LIGHT[0] + R[1][1] * LIGHT[1] + R[2][1] * LIGHT[2]
    lz = R[0][2] * LIGHT[0] + R[1][2] * LIGHT[1] + R[2][2] * LIGHT[2]
    K2 = 4.0
    base = min((H - 4) * 0.42, W * 0.21) * scale
    K1 = base * (K2 - 1.0)
    cx, cy = W / 2.0, (H - 4) / 2.0
    r00, r01, r02 = R[0]
    r10, r11, r12 = R[1]
    r20, r21, r22 = R[2]
    zb = {}
    lum = {}
    for i in range(len(X)):
        x, y, z = X[i], Y[i], Z[i]
        zz = r20 * x + r21 * y + r22 * z + K2
        ooz = 1.0 / zz
        xp = int(cx + 2.0 * K1 * ooz * (r00 * x + r01 * y + r02 * z))
        yp = int(cy - K1 * ooz * (r10 * x + r11 * y + r12 * z))
        key = (xp, yp)
        if ooz > zb.get(key, 0.0):
            zb[key] = ooz
            L = NX[i] * lx + NY[i] * ly + NZ[i] * lz
            lum[key] = (abs(L) if two_sided else L) + BIAS[i]
    ramp = theme["ramp"]
    out = {}
    nl = len(LUM) - 1
    for (xp, yp), L in lum.items():
        if 0 <= xp < W and 0 <= yp < H:
            li = max(0.0, min(1.0, (L + 0.15) / 1.15))
            out[(xp, yp)] = (LUM[int(round(li * nl))], gradient(ramp, li))
    return out, int(cy + base)

# ── target capture: run a command in a hidden pty, parse its output ──────────


def run_in_pty(argv, cols, rows):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    env = dict(os.environ, TERM=os.environ.get("TERM", "xterm-256color"), COLORTERM="truecolor",
               COLUMNS=str(cols), LINES=str(rows))
    try:
        proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env,
                                start_new_session=True)
    except OSError as e:
        os.close(master)
        os.close(slave)
        return f"ascii-launch: {e}\r\n".encode()
    os.close(slave)
    data = bytearray()
    deadline = time.time() + 15
    while time.time() < deadline:
        r, _, _ = select.select([master], [], [], 0.1)
        if r:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            data += chunk
        elif proc.poll() is not None:
            break
    try:
        proc.kill()
    except OSError:
        pass
    os.close(master)
    return bytes(data)


def xterm256(n, theme):
    if n < 16:
        return theme["ansi"][n]
    if n < 232:
        n -= 16
        lv = [0, 95, 135, 175, 215, 255]
        return (lv[n // 36], lv[(n // 6) % 6], lv[n % 6])
    g = 8 + (n - 232) * 10
    return (g, g, g)


def parse_screen(data, cols, rows, theme, want_cursor=False):
    """Small terminal emulator → {(x, y): (char, rgb)} (and the cursor).

    Only used to know where the program's characters sit for the morph; the
    real terminal is then fed the program's own bytes, so small misses here
    never show once the animation ends."""
    s = data.decode("utf-8", "replace")
    main, alt = {}, {}
    grid = main
    x = y = 0
    saved = (0, 0)
    top, bot = 0, rows - 1
    fg, bg, bold = None, None, False
    default = theme["foreground"]
    i, n = 0, len(s)

    def scroll_up(k=1, t=None, b_=None):
        nonlocal grid
        t = top if t is None else t
        b_ = bot if b_ is None else b_
        moved = {}
        for (cx, cy), v in grid.items():
            if cy < t or cy > b_:
                moved[(cx, cy)] = v
            elif cy - k >= t:
                moved[(cx, cy - k)] = v
        grid.clear()
        grid.update(moved)

    def scroll_down(k=1, t=None):
        t = top if t is None else t
        moved = {}
        for (cx, cy), v in grid.items():
            if cy < t or cy > bot:
                moved[(cx, cy)] = v
            elif cy + k <= bot:
                moved[(cx, cy + k)] = v
        grid.clear()
        grid.update(moved)

    def linefeed():
        nonlocal y
        if y == bot:
            scroll_up()
        elif y < rows - 1:
            y += 1

    def sgr(params):
        nonlocal fg, bg, bold
        ps = [int(p) if p.isdigit() else 0 for p in params.replace(":", ";").split(";")] or [0]
        k = 0
        while k < len(ps):
            p = ps[k]
            if p == 0:
                fg, bg, bold = None, None, False
            elif p == 1:
                bold = True
            elif p == 22:
                bold = False
            elif 30 <= p <= 37:
                fg = theme["ansi"][p - 30 + (8 if bold else 0)]
            elif 90 <= p <= 97:
                fg = theme["ansi"][p - 90 + 8]
            elif 40 <= p <= 47:
                bg = theme["ansi"][p - 40]
            elif 100 <= p <= 107:
                bg = theme["ansi"][p - 100 + 8]
            elif p == 39:
                fg = None
            elif p == 49:
                bg = None
            elif p in (38, 48) and k + 1 < len(ps):
                c = None
                if ps[k + 1] == 5 and k + 2 < len(ps):
                    c = xterm256(ps[k + 2], theme)
                    k += 2
                elif ps[k + 1] == 2 and k + 4 < len(ps):
                    c = (ps[k + 2], ps[k + 3], ps[k + 4])
                    k += 4
                if p == 38:
                    fg = c
                else:
                    bg = c
            k += 1

    while i < n:
        ch = s[i]
        if ch == "\x1b":
            nx = s[i + 1] if i + 1 < n else ""
            if nx == "[":
                j = i + 2
                while j < n and not ("@" <= s[j] <= "~"):
                    j += 1
                if j >= n:
                    break
                params, cmd = s[i + 2:j], s[j]
                priv = params[:1] in ("?", ">", "<", "=")
                nums = [int(p) if p.isdigit() else 0 for p in params.lstrip("?>=<").split(";")]
                num = max(1, nums[0]) if nums and nums[0] else 1
                if priv:
                    if cmd in "hl" and any(v in (47, 1047, 1049) for v in nums):
                        if cmd == "h":
                            if 1049 in nums:
                                saved = (x, y)
                            alt.clear()
                            grid = alt
                        else:
                            grid = main
                            if 1049 in nums:
                                x, y = saved
                elif cmd == "m":
                    sgr(params)
                elif cmd == "A":
                    y = max(0, y - num)
                elif cmd in "Be":
                    y = min(rows - 1, y + num)
                elif cmd in "Ca":
                    x = min(cols - 1, x + num)
                elif cmd == "D":
                    x = max(0, x - num)
                elif cmd == "E":
                    x, y = 0, min(rows - 1, y + num)
                elif cmd == "F":
                    x, y = 0, max(0, y - num)
                elif cmd in "G`":
                    x = min(cols - 1, num - 1)
                elif cmd == "d":
                    y = min(rows - 1, num - 1)
                elif cmd in "Hf":
                    r_ = nums[0] if nums and nums[0] else 1
                    c_ = nums[1] if len(nums) > 1 and nums[1] else 1
                    y, x = min(rows - 1, r_ - 1), min(cols - 1, c_ - 1)
                elif cmd == "J":
                    mode = nums[0] if nums else 0
                    if mode in (2, 3):
                        grid.clear()
                    else:
                        for k_ in list(grid):
                            if (mode == 0 and (k_[1] > y or (k_[1] == y and k_[0] >= x))) or \
                               (mode == 1 and (k_[1] < y or (k_[1] == y and k_[0] <= x))):
                                del grid[k_]
                elif cmd == "K":
                    mode = nums[0] if nums else 0
                    lo, hi = {0: (x, cols), 1: (0, x + 1), 2: (0, cols)}.get(mode, (0, cols))
                    for xx in range(lo, hi):
                        grid.pop((xx, y), None)
                elif cmd == "X":
                    for xx in range(x, min(cols, x + num)):
                        grid.pop((xx, y), None)
                elif cmd == "P":
                    row = {cx: v for (cx, cy), v in grid.items() if cy == y and cx >= x}
                    for cx in row:
                        grid.pop((cx, y), None)
                    for cx, v in row.items():
                        if cx - num >= x:
                            grid[(cx - num, y)] = v
                elif cmd == "@":
                    row = {cx: v for (cx, cy), v in grid.items() if cy == y and cx >= x}
                    for cx in row:
                        grid.pop((cx, y), None)
                    for cx, v in row.items():
                        if cx + num < cols:
                            grid[(cx + num, y)] = v
                elif cmd == "L":
                    if top <= y <= bot:
                        scroll_down(num, y)
                elif cmd == "M":
                    if top <= y <= bot:
                        scroll_up(num, y)
                elif cmd == "S":
                    scroll_up(num)
                elif cmd == "T":
                    scroll_down(num)
                elif cmd == "r":
                    top = (nums[0] - 1) if nums and nums[0] else 0
                    bot = (nums[1] - 1) if len(nums) > 1 and nums[1] else rows - 1
                    top, bot = max(0, min(top, rows - 1)), max(0, min(bot, rows - 1))
                    x = y = 0
                elif cmd == "s":
                    saved = (x, y)
                elif cmd == "u":
                    x, y = saved
                i = j + 1
                continue
            if nx in "]PX^_":  # OSC/DCS/...: skip to BEL or ST
                j = i + 2
                while j < n and s[j] != "\x07" and not (s[j] == "\x1b" and j + 1 < n and s[j + 1] == "\\"):
                    j += 1
                i = j + (1 if j < n and s[j] == "\x07" else 2)
                continue
            if nx == "7":
                saved = (x, y)
            elif nx == "8":
                x, y = saved
            elif nx == "M":  # reverse index
                if y == top:
                    scroll_down()
                else:
                    y = max(0, y - 1)
            elif nx == "D":
                linefeed()
            elif nx == "E":
                x = 0
                linefeed()
            elif nx == "c":
                main.clear()
                alt.clear()
                grid, x, y = main, 0, 0
            elif nx in "()#%":  # charset designations carry one more byte
                i += 1
            i += 2
            continue
        if ch == "\r":
            x = 0
        elif ch in "\n\x0b\x0c":
            linefeed()
        elif ch == "\t":
            x = min(cols - 1, (x // 8 + 1) * 8)
        elif ch == "\b":
            x = max(0, x - 1)
        elif ch >= " " and ch != "\x7f":
            if unicodedata.combining(ch):
                i += 1
                continue
            w = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
            if x + w > cols:
                x = 0
                linefeed()
            if ch == " " and bg is not None:
                grid[(x, y)] = ("█", bg)
            elif ch == " ":
                grid.pop((x, y), None)
            else:
                grid[(x, y)] = (ch, fg or default)
            if w == 2:
                grid.pop((x + 1, y), None)
            x += w
            if x >= cols:  # pending wrap: stay on the last column until the next char
                x = cols
        i += 1
    out = {k: v for k, v in grid.items() if 0 <= k[1] < rows and 0 <= k[0] < cols}
    if want_cursor:
        return out, (min(x, cols - 1), y)
    return out

# ── animation ────────────────────────────────────────────────────────────────


def ease_io(t):
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def ease_out(t):
    return 1 - (1 - t) ** 3


class Screen:
    def __init__(self, W, H, out):
        self.W, self.H, self.out = W, H, out

    def draw(self, cells):
        buf = ["\x1b[?2026h"]
        rows = {}
        for (x, y), v in cells.items():
            if 0 <= x < self.W and 0 <= y < self.H:
                rows.setdefault(y, {})[x] = v
        for y in range(self.H):
            buf.append(f"\x1b[{y + 1};1H")
            row = rows.get(y)
            if not row:
                buf.append("\x1b[2K")
                continue
            last = None
            line = []
            for x in range(self.W):
                v = row.get(x)
                if v is None:
                    line.append(" ")
                    continue
                ch, c = v
                if c != last:
                    line.append(f"\x1b[38;2;{c[0]};{c[1]};{c[2]}m")
                    last = c
                line.append(ch)
            buf.append("".join(line).rstrip() + "\x1b[0m\x1b[K")
        buf.append("\x1b[?2026l")
        self.out.write("".join(buf))
        self.out.flush()


class DumpScreen:
    def __init__(self, W, H, path):
        self.W, self.H, self.path, self.n = W, H, path, 0
        os.makedirs(path, exist_ok=True)

    def draw(self, cells):
        g = [[" "] * self.W for _ in range(self.H)]
        for (x, y), (ch, _) in cells.items():
            if 0 <= x < self.W and 0 <= y < self.H:
                g[y][x] = ch
        with open(os.path.join(self.path, f"{self.n:04d}.txt"), "w") as f:
            f.write("\n".join("".join(r).rstrip() for r in g))
        self.n += 1


def render_ripples(W, H, t, theme):
    """omalauncher's AsciiRipples: rings spreading from the centre over the whole screen."""
    WAVE, SPEED, aspect = 0.55, 6.5, 0.5
    cx, cy = W / 2.0, (H - 4) / 2.0
    reach = math.hypot(cx, cy / aspect) + 1
    ramp = theme["ramp"]
    nl = len(LUM) - 1
    out = {}
    for y in range(H):
        py = (y + 0.5 - cy) / aspect
        for x in range(W):
            r = math.hypot(x + 0.5 - cx, py)
            fade = 1 - r / reach
            if fade <= 0 or t * SPEED / WAVE - r < 0:
                continue
            v = math.cos(r * WAVE - t * SPEED)
            if v > 0.4:
                li = max(0.0, min(1.0, (v - 0.4) / 0.6 * (0.3 + 0.7 * fade)))
                out[(x, y)] = (LUM[int(round(li * nl))], gradient(ramp, li))
    return out, int(H - 4)


def noise(x, y, tick):
    h = (x * 374761393 + y * 668265263 + tick * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    h ^= h >> 16
    return (h & 0xFFFF) / 65536.0


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
GLYPHS = "01<>/\\|{}[]#%&*+=?"
INTRO_S, TYPE_FROM_S, MORPH_S, STAGGER = 0.8, 0.4, 0.9, 0.35


def spread(i, count, into):
    return 0 if count == 1 else (i * (into - 1) + (count - 1) // 2) // (count - 1)


def flights(S, T):
    """omalauncher's Flight.between: every source flies, every target is reached."""
    if not S or not T:
        return []
    out, reached = [], [False] * T
    for k in range(S):
        t = spread(k, S, T)
        out.append((k, t))
        reached[t] = True
    out += [(spread(t, T, S), t) for t in range(T) if not reached[t]]
    return out


def status_cells(title, t, W, y, theme, fade=0.0):
    """⠋  name▌ — spinner, then the name typed at 22 chars/s with a blinking cursor."""
    bg = theme.get("background", (0, 0, 0))
    acc = lerp_c(theme["accent"], bg, fade)
    mut = lerp_c(theme["foreground"], bg, fade)
    typed = min(len(title), max(0, int((t - TYPE_FROM_S) * 22)))
    x0 = (W - (len(title) + 4)) // 2
    cells = {(x0, y): (SPINNER[int(t * 12) % len(SPINNER)], acc)}
    for k, ch in enumerate(title[:typed]):
        if ch != " ":
            cells[(x0 + 3 + k, y)] = (ch, mut)
    if int(t * 2) % 2 == 0:
        cells[(x0 + 3 + typed, y)] = ("▌", acc)
    return cells


def animate(shape_name, title, W, H, screen, theme, ready, wait=None, fps=30, clock=None, min_spin=1.6):
    """Play the splash. ready(t) → the program's first screen as a cell grid once
    it is in, else None. wait(seconds) idles between frames (and keeps IO moving)."""
    rows_avail = H - 1
    flat = shape_name == "ripples"
    if not flat:
        shape = build_shape(shape_name, max(0.7, min(1.6, rows_avail / 34)))
        _, _, spin, init = shape

    real = clock is None
    t0 = time.time()
    vt = [0.0]
    now = (lambda: time.time() - t0) if real else (lambda: vt[0])

    def tick(frame_start):
        if real:
            (wait or time.sleep)(max(0.0, 1.0 / fps - (time.time() - frame_start)))
        else:
            vt[0] += 1.0 / fps

    scramble = theme["scramble"]
    # phase 1: scrambled intro → spinning shape + status, until the program's first screen is in
    while True:
        fs = time.time()
        t = now()
        intro = min(1.0, t / INTRO_S)
        if flat:
            cells, bottom = render_ripples(W, rows_avail, t, theme)
        else:
            ang = tuple(init[k] + spin[k] * t for k in range(3))
            scale = 0.55 + 0.45 * (1 - (1 - intro) ** 3)
            cells, bottom = render_shape(shape, W, rows_avail, ang, scale, theme)
        if intro < 1:
            tk = int(t * 30)
            cells = {(x, y): ((GLYPHS[int(noise(y, x, tk) * len(GLYPHS))], scramble)
                              if noise(x, y, tk) > intro else v)
                     for (x, y), v in cells.items()}
        sy = min(rows_avail - 1, bottom + 2)
        frame = dict(cells)
        frame.update(status_cells(title, t, W, sy, theme))
        screen.draw(frame)
        target = ready(t) if t >= min_spin else None
        if target is not None:
            break
        tick(fs)
    t_break = t

    # phase 2: morph — the frozen shape's cells fly to the program's cells
    src = sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    if target:
        tgt = sorted(target.items(), key=lambda kv: (kv[0][1], kv[0][0]))
        pairs = flights(len(src), len(tgt))
    else:  # nothing on screen: the shape just crumbles away into the background
        bgc = theme.get("background", (0, 0, 0))
        tgt = [((x + random.randint(-8, 8), y + random.randint(3, 14)), (" ", bgc)) for (x, y), _ in src]
        pairs = [(k, k) for k in range(len(src))]
    plan = []
    for s_i, d_i in pairs:
        (sx, sy0), (sch, scol) = src[s_i]
        (tx, ty), (tch, tcol) = tgt[d_i]
        plan.append((sx, sy0, sch, scol, tx, ty, tch, tcol, noise(sx * 131 + sy0, d_i, 0), s_i, d_i))
    while True:
        fs = time.time()
        t = now()
        m = min(1.0, (t - t_break) / MORPH_S)
        tk = int(m * 40)
        frame = {}
        landed = []
        for sx, sy0, sch, scol, tx, ty, tch, tcol, seed, s_i, d_i in plan:
            p = max(0.0, min(1.0, (m - seed * STAGGER) / (1 - STAGGER)))
            e = 4 * p ** 3 if p < 0.5 else 1 - (-2 * p + 2) ** 3 / 2
            arc = math.sin(e * math.pi) * (seed - 0.5) * 12  # sideways swing, in cells
            x = int(round(sx + (tx - sx) * e + arc))
            y = int(round(sy0 + (ty - sy0) * e))
            if p < 0.3:
                ch = sch
            elif p < 0.62:
                ch = GLYPHS[int(noise(s_i, d_i, tk) * len(GLYPHS))]
            else:
                ch = tch
            col = lerp_c(scol if p < 0.3 else scramble, tcol, max(0.0, min(1.0, (p - 0.3) / 0.7)))
            if p >= 1:
                landed.append(((x, y), (ch, col)))
            else:
                frame[(x, y)] = (ch, col)
        frame.update(landed)  # landed cells win over passers-by
        frame.update(status_cells(title, t, W, sy, theme, fade=min(1.0, m * 4)))
        screen.draw(frame)
        if m >= 1:
            break
        tick(fs)
    screen.draw(target)
    return target


# ── live launcher: run a program behind the splash, then hand the terminal over ─

# Things a program asks the terminal at start-up. While the splash is up they are
# passed to the real terminal (whose answers come back on stdin and go to the
# program); cursor-position reports are answered from our own emulator. They are
# stripped from the replay so the terminal is not asked twice.
QUERY_RE = re.compile(
    rb"\x1b\[[>=]?0?c"                      # DA1 / DA2 / DA3
    rb"|\x1b\[\??[56]n"                     # status / cursor position report
    rb"|\x1b\[\?u"                          # kitty keyboard flags
    rb"|\x1b\[>0?q"                         # XTVERSION
    rb"|\x1b\[\??[\d;]*\$p"                 # DECRQM
    rb"|\x1b\[(?:1[134689]|2[01])t"         # window/cell size reports
    rb"|\x1b\](?:4;\d+|1[0-9]|52;[a-z]*);\?(?:\x07|\x1b\\)"  # colour / clipboard queries
    rb"|\x1bP(?:\+q|\$q)[^\x1b]*\x1b\\"     # XTGETTCAP / DECRQSS
)
COMPLETE_RE = re.compile(rb"\x1b(?:\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]|\][^\x07\x1b]*(?:\x07|\x1b\\)"
                         rb"|P[^\x1b]*\x1b\\|[^\[\]P])")

QUIET_S = 0.35     # first screen = visible text, then this long with nothing new,
SETTLE_S = 1.2     # or visible text for this long (for programs that never go quiet),
MAX_WAIT_S = 12.0  # or whatever is there by then (dissolves if nothing)
INVISIBLE_RE = re.compile(rb"\x1b\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]|\x1b[\]P_^X][^\x07\x1b]*(?:\x07|\x1b\\)?"
                          rb"|\x1b.|[\x00-\x20\x7f]")


def term_size():
    try:
        r, c, _, _ = struct.unpack("HHHH", fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ, b"\0" * 8))
        if r and c:
            return c, r
    except OSError:
        pass
    return shutil.get_terminal_size()


class Session:
    def __init__(self, argv, W, H, theme):
        self.W, self.H, self.theme = W, H, theme
        self.buf = bytearray()
        self.scan_from = 0
        self.first_out = self.last_out = self.visible_at = None
        self.start = time.time()
        self.status = None
        self.passthrough = False
        env = dict(os.environ, ASCII_LAUNCH_ACTIVE="1")
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.execvpe(argv[0], argv, env)
            except OSError as e:
                os.write(2, f"ascii-launch: {argv[0]}: {e.strerror}\r\n".encode())
            os._exit(127)
        self.pid, self.master = pid, fd
        self.resize(W, H)
        # wake select() as soon as a signal (window resize) arrives
        self.wake_r, wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(wake_w, False)
        signal.set_wakeup_fd(wake_w)

    def resize(self, W, H):
        self.W, self.H = W, H
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", H, W, 0, 0))

    def _out(self, data):
        if self.passthrough:
            os.write(1, data)
            return
        now = time.time()
        if self.first_out is None:
            self.first_out = now
        self.last_out = now
        if self.visible_at is None and INVISIBLE_RE.sub(b"", data):
            self.visible_at = now
        self.buf += data
        self._queries()

    def _queries(self):
        b = self.buf
        end = self.scan_from
        for mt in QUERY_RE.finditer(b, self.scan_from):
            q = mt.group()
            if q.endswith(b"6n"):
                _, (cx, cy) = parse_screen(bytes(b[:mt.start()]), self.W, self.H, self.theme, True)
                ans = f"\x1b[{'?' if b'?' in q else ''}{cy + 1};{cx + 1}R".encode()
                os.write(self.master, ans)
            elif q.endswith(b"5n"):
                os.write(self.master, b"\x1b[0n")
            else:
                os.write(1, q)
            end = mt.end()
        # don't step past a sequence that is still arriving
        tail_at = max(end, len(b) - 64)
        k = b.rfind(b"\x1b", tail_at)
        if k >= 0 and not COMPLETE_RE.match(b, k):
            self.scan_from = k
        else:
            self.scan_from = len(b)

    def pump(self, timeout):
        """Move bytes for up to `timeout` seconds: keys → program, program → buffer/screen."""
        if self.status is not None and self.master is None:
            time.sleep(timeout)
            return
        try:
            r, _, _ = select.select([0, self.master, self.wake_r], [], [], timeout)
        except InterruptedError:
            return
        if self.wake_r in r:
            try:
                os.read(self.wake_r, 512)
            except BlockingIOError:
                pass
        if 0 in r:
            try:
                data = os.read(0, 65536)
            except OSError:
                data = b""
            if data:
                os.write(self.master, data)
        if self.master in r:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                data = b""
            if data:
                self._out(data)
            else:
                self._reap()

    def _reap(self):
        try:
            _, st = os.waitpid(self.pid, 0)
            self.status = os.waitstatus_to_exitcode(st)
        except ChildProcessError:
            self.status = self.status or 0
        os.close(self.master)
        self.master = None

    def ready(self, t):
        now = time.time()
        if self.status is not None or now - self.start >= MAX_WAIT_S or (
                self.visible_at is not None and
                (now - self.last_out >= QUIET_S or now - self.visible_at >= SETTLE_S)):
            return parse_screen(bytes(self.buf), self.W, self.H, self.theme)
        return None

    def replay(self):
        return QUERY_RE.sub(b"", bytes(self.buf))


def launch(argv, shape, title):
    if not (os.isatty(0) and os.isatty(1)) or os.environ.get("ASCII_LAUNCH") == "0" \
            or os.environ.get("ASCII_LAUNCH_ACTIVE"):
        os.execvp(argv[0], argv)
    if shutil.which(argv[0]) is None and "/" not in argv[0]:
        sys.stderr.write(f"ascii-launch: {argv[0]}: command not found\n")
        sys.exit(127)
    W, H = term_size()
    if W < 50 or H < 16:
        os.execvp(argv[0], argv)
    theme = load_theme()
    saved = termios.tcgetattr(0)
    sess = Session(argv, W, H, theme)
    resized = []
    signal.signal(signal.SIGWINCH, lambda *_: resized.append(1))
    out = sys.stdout

    def wait(dt):
        end = time.time() + dt
        while True:
            if resized:
                resized.clear()
                if sess.master is not None:
                    sess.resize(*term_size())
            left = end - time.time()
            if left <= 0 or (sess.passthrough and sess.master is None):
                break
            sess.pump(left)

    try:
        tty.setraw(0)
        # push what's on screen into scrollback, then draw on a clean page
        out.write(f"\x1b[?25l\x1b[{H};1H" + "\n" * H + "\x1b[H")
        out.flush()
        animate(shape, title, W, H, Screen(W, H, out), theme, sess.ready, wait=wait)
        # hand over: the real terminal now gets exactly what the program drew
        out.write("\x1b[?2026h\x1b[0m\x1b[H\x1b[2J\x1b[?25h")
        out.flush()
        os.write(1, sess.replay())
        out.write("\x1b[?2026l")
        out.flush()
        sess.passthrough = True
        while sess.master is not None:
            wait(1.0)
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, saved)
        out.write("\x1b[0m\x1b[?25h")
        out.flush()
    return sess.status or 0


def pick_shape(choice):
    pool = [s for s in os.environ.get("ASCII_LAUNCH_SHAPES", "").split(",") if s in SHAPES] or list(SHAPES)
    if choice in (None, "random"):
        return random.choice(pool)
    if choice not in SHAPES:
        sys.exit(f"ascii-launch: unknown shape {choice!r} (one of: {', '.join(SHAPES)})")
    return choice


def demo(a, argv, title):
    shapes = list(SHAPES) if a.shape in (None, "all") else [pick_shape(a.shape)]
    theme = load_theme()

    def runner(W, rows):
        result = {}
        th = threading.Thread(target=lambda: result.update(raw=run_in_pty(argv, W, rows)), daemon=True)
        th.start()
        ready = lambda t: None if th.is_alive() else parse_screen(result.get("raw", b""), W, rows, theme)
        return result, ready

    if a.dump:
        W, H = (int(v) for v in a.size.lower().split("x"))
        for name in shapes:
            scr = DumpScreen(W, H, os.path.join(a.dump, name))
            t = time.time()
            _, ready = runner(W, H - 1)
            animate(name, title, W, H, scr, theme, ready, fps=a.fps, clock="virtual")
            print(f"{name}: {scr.n} frames, {1000 * (time.time() - t) / scr.n:.1f} ms/frame")
        return 0

    out = sys.stdout
    W, H = shutil.get_terminal_size()
    signal.signal(signal.SIGINT, lambda *_: (out.write("\x1b[0m\x1b[?25h\n"), out.flush(), sys.exit(130)))
    out.write("\x1b[?25l\x1b[2J\x1b[H")
    try:
        for i, name in enumerate(shapes):
            result, ready = runner(W, H - 1)
            animate(name, title, W, H, Screen(W, H, out), theme, ready, fps=a.fps)
            out.write("\x1b[?2026h\x1b[0m\x1b[2J\x1b[H")
            out.write(result.get("raw", b"").decode("utf-8", "replace"))
            out.write("\x1b[?2026l")
            out.flush()
            if i < len(shapes) - 1:
                time.sleep(1.4)
                out.write("\x1b[0m\x1b[2J\x1b[H")
    finally:
        out.write("\x1b[0m\x1b[?25h")
        out.flush()
    return 0


def main():
    ap = argparse.ArgumentParser(
        prog="ascii-launch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-s", "--shape", help="one of: " + ", ".join(SHAPES) +
                    ", random (default; pool from $ASCII_LAUNCH_SHAPES)" + ", all (demo only)")
    ap.add_argument("-t", "--title", help="name typed under the shape (default: command name)")
    ap.add_argument("--demo", action="store_true", help="cycle shapes into a command's output (default fastfetch)")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--dump", metavar="DIR", help="demo: write frames as text files instead of drawing")
    ap.add_argument("--size", default="100x40", help="WxH for --dump")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="command and its arguments")
    a = ap.parse_args()
    argv = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if a.demo or a.dump:
        argv = argv or ["fastfetch"]
        return demo(a, argv, a.title or os.path.basename(argv[0]))
    if not argv:
        ap.error("give a command to launch, e.g. ascii-launch claude (or --demo)")
    return launch(argv, pick_shape(a.shape), a.title or os.path.basename(argv[0]))


if __name__ == "__main__":
    sys.exit(main())
