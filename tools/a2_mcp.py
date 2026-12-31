#!/usr/bin/env python3
"""a2_mcp.py - an MCP server (stdio, Python standard library only) for the Apple II in FujiNet Go.

An AI agent (Claude Code: the kit's .mcp.json) drives the emulated Enhanced Apple //e with its
built-in FujiNet and debugs a program in it: text screen, screenshots, keys, joystick, registers,
memory (with its banks), disassembly with labels, breakpoints (execute, read, write, with
conditions), stepping, the instruction trace, the soft switches and the FujiNet link. It talks to
tools/a2ctl (make mcp), which runs FujiNet Go's session with its debugger engine on the socket
build/mcp/a2.sock; start it first.

Addresses and conditions are given to FujiNet Go's debugger console as they are: $C000, 0xC000,
49152, a label (_main, from cc65's -Ln file), expressions ([$0300] = a byte, {$FFFC} = a word,
registers a x y sp pc, labels, C operators), a bank prefix (aux:$0400, main:, lc1:, lc2:, rom:).
"""
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import a2_chips  # noqa: E402  (what the soft switches mean)

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(KIT, "build", "mcp")
SOCK = os.path.join(DIR, "a2.sock")
PROTO = "2025-06-18"


class Error(Exception):
    pass


class Session:
    def __init__(self):
        self.f = None
        self.labels_done = False
        self.tracing = self.asked = False       # the console's trace is on; the user wanted it

    # ---- the socket
    def q(self, line, timeout=15):
        for attempt in (0, 1):
            try:
                if not self.f:
                    self.sock = socket.socket(socket.AF_UNIX)
                    self.sock.connect(SOCK)
                    self.f = self.sock.makefile("rw")
                    self.tracing = self.asked = False       # a2ctl switched it off with the last connection
                self.sock.settimeout(timeout)
                self.f.write(line + "\n")
                self.f.flush()
                out = []
                while True:
                    ln = self.f.readline()
                    if not ln:
                        raise OSError("closed")
                    ln = ln.rstrip("\n")
                    if ln == ".":
                        break
                    out.append(ln)
                break
            except OSError as e:
                self.f = None
                if line == "quit":
                    return []
                if attempt:
                    raise Error(f"no connection to a2ctl ({SOCK}: {e}) - start it first: make mcp "
                                "[DISK=image.po] [MCP_HIDDEN=1] in the kit")
        if not out or out[0] != "ok":
            raise Error(out[0][4:] if out and out[0].startswith("err") else f"answer {out!r}")
        if not self.labels_done and line != "quit":
            self.labels_done = True
            self.auto_labels()
        return out[1:]

    def dbg(self, cmd, timeout=15):
        out = "\n".join(self.q("dbg " + cmd, timeout)).rstrip()
        if out.startswith("error:") or out.startswith("the machine is running"):
            raise Error(out)
        return out

    def kv(self, lines):
        return dict(ln.split(" ", 1) for ln in lines if " " in ln)

    def status_d(self):
        return self.kv(self.q("status"))

    def stopped(self):
        return self.status_d()["state"] == "stopped"

    def session(self):
        try:
            with open(os.path.join(DIR, "session.json")) as f:
                return json.load(f)
        except OSError:
            return {}

    def auto_labels(self):
        p = self.session().get("labels")
        if p and os.path.exists(p):
            try:
                self.dbg(f"labels {p}")
            except Error:
                pass

    def report(self, st=None):
        st = st or self.status_d()
        r = {"state": st["state"], "reason": st["reason"], "pc": f"${int(st['pc'], 16):04X}",
             "frame": int(st["frame"])}
        m = re.match(r"(read|write)\s+\$([0-9A-Fa-f]{4})", st["reason"])
        if m and a2_chips.hit(m[1], int(m[2], 16)):
            r["watch"] = f"{a2_chips.hit(m[1], int(m[2], 16))} (${m[2].upper()} is {'read' if m[1] == 'read' else 'written'})"
        elif m and st["state"] == "stopped":
            r["watch"] = f"${m[2].upper()} is {'read' if m[1] == 'read' else 'written'}"
        if m and st["state"] == "stopped":          # it stops behind the instruction that did it
            last = [x[1] for x in re.finditer(r"^\s*\d+\s+\d+\s+([0-9A-Fa-f]{4})\b", self.dbg("trace 1"), re.M)]
            if last:
                r["watch"] += f" by the instruction at ${last[-1].upper()}"
        if st.get("keys") == "1":
            r["keys"] = "still being typed"
        if st["state"] == "stopped":
            lines = [ln for ln in self.dbg(f"disasm ${int(st['pc'], 16):04X} 1").splitlines() if ln.strip()]
            for ln in lines:
                if ln.endswith(":"):
                    r["at"] = ln[:-1].strip()
                else:
                    r["instruction"] = re.sub(r"\s+", " ", ln.strip().lstrip(">").strip())
        return json.dumps(r, indent=1)

    def need_stopped(self):
        if not self.stopped():
            raise Error("running - pause first (or set a breakpoint and wait_for_stop)")

    def ensure_running(self):
        if self.stopped():
            self.q("go")

    # ---- tools
    def t_status(self):
        r = json.loads(self.report())
        st = self.status_d()
        r["fujinet"] = st.get("fujinet")
        r["breakpoints"] = self.dbg("breaks")
        r["disk"] = self.session().get("disk")
        return json.dumps(r, indent=1)

    def t_screen_text(self, cols=None):
        if cols is None:
            io = self.dbg("io")
            cols = 80 if re.search(r"80COL\s+on", io) else 40
        lines = self.q("text80" if int(cols) == 80 else "text")
        while lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines) or "(empty)"

    def t_screenshot(self, path=None):
        p = os.path.abspath(path) if path else os.path.join(DIR, "screen.png")
        self.q(f"shot {p}")
        with open(p, "rb") as f:
            data = base64.b64encode(f.read()).decode()
        return [{"type": "image", "data": data, "mimeType": "image/png"},
                {"type": "text", "text": f"saved as {p}"}]

    def keys(self, script):
        self.ensure_running()
        self.q("keys " + script)
        end = time.time() + 120
        while time.time() < end:
            time.sleep(0.05)
            busy, err = (self.q("keysbusy") + [""])[:2]
            if busy == "0":
                if err:
                    raise Error(err)
                return
            if self.stopped():
                raise Error("stopped while typing (the keys go on when it runs): " + self.report())
        raise Error("keys still being typed after 120 s")

    def t_type_text(self, text):
        parts = []
        for i, chunk in enumerate(text.replace("\r\n", "\n").split("\n")):
            if i:
                parts.append("key RETURN")
            if chunk:
                if ";" in chunk:
                    for j, piece in enumerate(chunk.split(";")):
                        if j:
                            parts.append("key SEMICOLON")
                        if piece:
                            parts.append("type " + piece)
                else:
                    parts.append("type " + chunk)
        self.keys("; ".join(parts))
        return f"typed {len(text)} characters"

    def t_press_key(self, key, frames=3):
        k = key.strip() if len(key.strip()) else key
        k = re.sub(r"(?i)^(ctrl|control)[+-]", "CTRL-", k)
        if k == ";":
            k = "SEMICOLON"
        self.keys(f"key {k} {int(frames)}")
        return f"pressed {key}"

    def t_joystick(self, direction, frames=10):
        self.keys(f"joy {direction} {int(frames)}")
        return f"joystick {direction} for {frames} frames"

    def t_button(self, button=0, frames=10):
        self.keys(f"button {int(button)} {int(frames)}")
        return f"button {button} ({'Open' if int(button) == 0 else 'Closed'} Apple) for {frames} frames"

    def t_run_frames(self, frames=60):
        st = self.kv(self.q(f"frames {int(frames)}", timeout=int(frames) / 60 * 3 + 15))
        return self.report(st)

    def t_wait_for_stop(self, timeout_ms=10000):
        st = self.kv(self.q(f"wait {int(timeout_ms)}", timeout=timeout_ms / 1000 + 10))
        return self.report(st)

    def t_continue(self):
        self.q("go")
        return "running"

    def t_pause(self):
        self.q("stop")
        return self.report()

    def t_step(self, count=1, mode="into"):
        self.need_stopped()
        cmd = {"into": f"step {int(count)}", "over": "over", "out": "out"}.get(mode)
        if not cmd:
            raise Error("mode: into, over or out")
        n = int(count) if mode != "into" else 1
        for _ in range(n):
            self.dbg(cmd)
            st = self.kv(self.q("wait 5000", timeout=15))
            if st["state"] != "stopped":
                self.q("stop")
                return f"{mode} did not come back within 5 s - paused:\n" + self.report()
        return self.report()

    def t_registers(self):
        return self.dbg("regs")

    def t_set_register(self, name, value):
        self.need_stopped()
        self.dbg(f"set {name} {value}")
        return self.dbg("regs")

    def in_ram(self, addr, length):
        """bank "ram": what the program's memory holds, whatever is switched in at this moment: the main 48K, and
        above $D000 the language card's RAM under the ROM (at $D000 the bank that is chosen now).
        [(console address, length)]; $C000-$CFFF is no memory"""
        t = str(addr).strip()
        m = re.fullmatch(r"(?:\$|0x)([0-9A-Fa-f]{1,4})|(\d{1,5})", t)
        if not m:
            raise Error("bank ram: addr as a number, like $2000")
        a = int(m[1], 16) if m[1] else int(m[2])
        end = a + length
        if a < 0xD000 and end > 0xC000:
            raise Error("$C000-$CFFF is hardware and the cards' ROMs, no memory")
        if end > 0x10000:
            raise Error("that is outside the memory")
        if end <= 0xC000:
            return [(f"main:${a:04X}", length)]
        low = "lc1" if re.search(r"^\s*LC\s+bank 1", self.dbg("io"), re.M) else "lc2"
        out = [(f"{low}:${a:04X}", min(end, 0xE000) - a)] if a < 0xE000 else []
        if end > 0xE000:
            out.append((f"lchi:${max(a, 0xE000):04X}", end - max(a, 0xE000)))
        return out

    def dump(self, addr, length):
        """the console's dump; it gives at most 256 bytes at a time"""
        out = self.dbg(f"mem {addr} {min(length, 256)}")
        first = re.search(r"^([0-9A-Fa-f]{4})  ", out, re.M)
        if length <= 256 or not first:
            return out
        m = re.match(r"\s*([A-Za-z]\w*:)", str(addr))
        a, end = int(first[1], 16) + 256, min(int(first[1], 16) + length, 0x10000)
        parts = [out]
        while a < end:
            more = self.dbg(f"mem {m[1] if m else ''}${a:04X} {min(256, end - a)}")
            parts.append("\n".join(ln for ln in more.splitlines() if re.match(r"[0-9A-Fa-f]{4}  ", ln)))
            a += 256
        return "\n".join(parts)

    @staticmethod
    def bank_known(bank):
        if bank not in (None, "", "ram"):
            raise Error('bank: ram, or a prefix at the address (aux:$0400)')
        return bank == "ram"

    def t_read_memory(self, addr, length=64, bank=None):
        length = int(length)
        if not 1 <= length <= 0x10000:
            raise Error("length: 1 to 65536")
        if self.bank_known(bank):
            return "\n".join(self.dump(a, n) for a, n in self.in_ram(addr, length))
        return self.dump(addr, length)

    def t_write_memory(self, addr, data, bank=None):
        vals = re.findall(r"[0-9a-fA-F]{2}", re.sub(r"0x|\$|[\s,]", " ", data).replace(" ", ""))
        if not vals:
            raise Error("data: hex bytes, e.g. 'a9 00 60'")
        parts, out, i = self.in_ram(addr, len(vals)) if self.bank_known(bank) else [(addr, len(vals))], [], 0
        for a, n in parts:
            out.append(self.dbg(f"poke {a} " + " ".join("$" + v for v in vals[i:i + n])))
            i += n
        return "\n".join(out).strip() or f"{len(vals)} bytes at {addr}"

    # ---- freeze and restore: AppleWin's own save state (tools/a2state.cpp)
    WHOLE = b"# the whole machine, sha256 "

    def state_file(self, path):
        if path and (not os.path.isabs(path) or "\n" in path):
            raise Error("path: a full path, please")
        return path or os.path.join(DIR, "freeze.a2state")

    @classmethod
    def whole_state(cls, d):
        """AppleWin's text with our last line, which says that nothing is missing: AppleWin itself switches the
        machine off and on again when it does not like a file"""
        i = d.rfind(cls.WHOLE)
        return i > 0 and d[i:] == cls.WHOLE + hashlib.sha256(d[:i]).hexdigest().encode() + b"\n"

    # the cards of FujiNet Go that write nothing into AppleWin's file: without these lines they would be gone after a
    # restore. Its Super Serial Card is a stand-in without a port, the values only have to be there
    DIP = "\n".join(f"        {k}:\n          Baud Rate: 9600\n          Firmware mode: 0\n          Stop Bits: 1\n"
                    "          Byte Size: 8\n          Parity: 0\n          Linefeed: true\n          Interrupts: false"
                    for k in ("DIPSW Default", "DIPSW Current"))
    SILENT = {"FujiNet SmartPort": "      Card: SmartPortOverSlip\n      Version: 1\n      State:\n",
              "Super Serial Card": "      Card: Super Serial Card\n      Version: 2\n      State:\n" + DIP + """
        Control Byte: 0x00
        Command Byte: 0x00
        TX IRQ Pending: false
        RX IRQ Pending: false
        Written TX: true
        Support DCD: false
        Serial Port Name: ""
"""}

    def with_cards(self, d):
        out = ""
        for slot, name in re.findall(r"^\s+([1-7])\s+(\S.*?)(?:\s+<-.*)?$", self.dbg("io"), re.M):
            if name in self.SILENT and not re.search(rb"^    " + slot.encode() + rb":", d, re.M):
                out += f"    {slot}:\n" + self.SILENT[name]
        m = re.search(rb"^  Type: Slots\n  Version: \d+\n  State:\n", d, re.M)
        return d[:m.end()] + out.encode() + d[m.end():]

    def standing(self, what):
        """does it while the machine stands still, then it runs on if it ran"""
        ran = not self.stopped()
        if ran:
            self.q("stop")
        try:
            return what()
        finally:
            if ran:
                self.q("go")

    def t_freeze(self, path=None):
        path, tmp = self.state_file(path), os.path.join(DIR, "state.tmp")
        if not os.path.isdir(os.path.dirname(path)):
            raise Error(f"the folder {os.path.dirname(path)} does not exist")
        if os.path.isdir(path):
            raise Error(f"{path} is a folder")
        if os.path.exists(tmp):
            os.unlink(tmp)
        self.standing(lambda: self.q(f"save {tmp}", timeout=30))
        try:
            with open(tmp, "rb") as f:
                d = f.read()
        except OSError:
            d = b""
        if not re.search(rb"^\s*Main Memory:", d, re.M) or not re.search(rb"^  Type: Slots\n  Version: \d+\n  State:\n", d, re.M):
            raise Error("AppleWin could not save its state")
        d = self.with_cards(d)
        with open(tmp, "wb") as f:
            f.write(d + self.WHOLE + hashlib.sha256(d).hexdigest().encode() + b"\n")
        shutil.move(tmp, path)
        return json.dumps(dict(json.loads(self.report()), saved=path, bytes=os.path.getsize(path)))

    def t_restore(self, path=None):
        path = self.state_file(path)
        try:
            with open(path, "rb") as f:
                d = f.read()
        except (FileNotFoundError, IsADirectoryError):
            raise Error(f"{path} is no file: freeze first")
        if not self.whole_state(d):
            raise Error(f"{path} is no whole state file of this kit's Apple II")
        cycles = re.search(rb"^\s*Cumulative Cycles:\s*(0x[0-9A-Fa-f]+|\d+)", d, re.M)
        tmp = os.path.join(DIR, "state.tmp")
        shutil.copyfile(path, tmp)

        def load():
            self.q(f"load {tmp}", timeout=30)
            now = self.kv(self.q("regs"))
            if cycles and int(now["cycles"]) != int(cycles[1], 0):
                raise Error("AppleWin did not take the state: the machine was switched off and on again")
        try:
            self.standing(load)
        finally:
            os.unlink(tmp)
        r = dict(json.loads(self.report()), restored=path)
        if r["state"] == "stopped":
            r["reason"] = "restored"
            r.pop("watch", None)
        return json.dumps(r)

    def t_disassemble(self, addr=None, count=16):
        return self.dbg(f"disasm {addr if addr is not None else 'pc'} {int(count)}")

    def t_breakpoint(self, action="list", addr=None, kind="exec", condition=None, watch=None):
        if watch is not None:       # "write:ADDR", the form of the kits' other servers
            m = re.match(r"\s*(read|write)\s*:\s*(.+?)\s*$", str(watch), re.I)
            if not m:
                raise Error("watch: read:ADDR or write:ADDR")
            kind, addr = m[1].lower(), m[2]
            first = re.match(r"\$([0-9A-Fa-f]{4})\b", addr)
            if action == "add" and kind == "write" and first and a2_chips.reads_too(int(first[1], 16)):
                self.dbg(f"bpr {addr}" + (f" {condition}" if condition else ""))     # a read switches it too
        if action == "add":
            if addr is None:
                raise Error("add: addr (or a range lo-hi for read/write)")
            cmd = {"exec": "break", "read": "bpr", "write": "bpw"}.get(kind)
            if not cmd:
                raise Error("kind: exec, read or write")
            if kind != "exec" and not self.tracing:      # says afterwards which instruction it was
                self.dbg("trace on")
                self.tracing = True
            out = self.dbg(f"{cmd} {addr}" + (f" {condition}" if condition else ""))
            return out + "\n" + self.dbg("breaks")
        if action in ("del", "delete", "remove"):
            if addr is None:
                raise Error("del: addr or the breakpoint's number")
            self.dbg(f"delete {addr}")
        elif action == "clear":
            self.dbg("clear")
            if self.tracing and not self.asked:
                self.dbg("trace off")
                self.tracing = False
        elif action != "list":
            raise Error("action: add, del, clear, list")
        return self.dbg("breaks")

    def t_trace(self, action="show", count=20):
        if action in ("on", "off", "clear"):
            if action != "clear":
                self.tracing = self.asked = action == "on"
            return self.dbg(f"trace {action}") or f"trace {action}"
        return self.dbg(f"trace {int(count)}")

    def t_machine(self, what="io"):
        if what not in ("io", "video", "fujinet", "bank", "log"):
            raise Error("what: io (soft switches, slots, memory map), video, fujinet (the link), bank, "
                        "log (FujiNet's console log)")
        if what == "log":
            return "\n".join(self.q("fujinet")[-120:])
        return self.dbg(what)

    def t_chips(self):
        state = self.status_d()["state"]
        return json.dumps({"state": state, "chips": a2_chips.chips(self.dbg("io"), self.dbg("video"))})

    def t_load_labels(self, path=None):
        p = path or self.session().get("labels")
        if not p:
            raise Error("path: cc65's label file (cl65 ... -Ln NAME.lbl)")
        return self.dbg(f"labels {os.path.abspath(p)}")

    def t_start_program(self, disk=None, break_at="_main", labels=None):
        name = disk or self.session().get("disk")
        sd = os.path.join(KIT, "build", "mcp-data", "fujinet", "SD")
        if disk and os.path.sep in disk:
            shutil.copy(disk, sd)
            name = os.path.basename(disk)
        if not name or not os.path.exists(os.path.join(sd, name)):
            raise Error(f"no disk {name!r} on the SD card ({sd}) - give a path to copy it there")
        st = self.kv(self.q(f"boot {name}", timeout=30))
        notes = [f"powered on with {name} in drive 1 (FujiNet, CONFIG off)"]
        lab = labels or (os.path.splitext(disk)[0] + ".lbl" if disk and os.path.sep in disk else None) \
            or self.session().get("labels")
        if lab and os.path.exists(lab):
            notes.append(self.dbg(f"labels {os.path.abspath(lab)}"))
        if break_at:
            try:
                self.dbg(f"break {break_at}")
            except Error as e:
                notes.append(f"no breakpoint at {break_at}: {e}")
                break_at = None
        self.q("go")
        if break_at:
            st = self.kv(self.q("wait 30000", timeout=45))
            try:
                self.dbg(f"delete {break_at}")
            except Error:
                pass
            if st["state"] != "stopped":
                self.q("stop")
                notes.append(f"did not reach {break_at} within 30 s")
        r = json.loads(self.report())
        r["notes"] = notes
        return json.dumps(r, indent=1)

    def t_monitor(self, command):
        c = command.strip()
        if re.match(r"(run|go)\b", c):
            return self.t_continue()
        return self.dbg(c, timeout=30) or "(no output)"

    def t_reset(self, cold=False):
        self.q("reset cold" if cold else "reset")
        return "cold start (power cycle)" if cold else "Ctrl-Reset"

    def t_quit(self):
        self.q("quit")
        return "a2ctl closed"


ADDR = {"type": "string", "description": "$hex, 0xhex, decimal, label (_main) or expression; bank prefix aux: main: lc1: ..."}
BANK = {"type": "string", "enum": ["ram"], "description": "ram: the main memory and, from $D000, the language card's RAM under the "
                                                         "ROM, whatever is switched in now (addr as a number)"}
TOOLS = [
    ("status", "State (running or stopped, why, where), frame, FujiNet link, breakpoints, disk.", {}),
    ("screen_text", "The text screen as text (40 or 80 columns, chosen from the 80COL switch).",
     {"cols": {"type": "integer", "description": "40 or 80"}}),
    ("screenshot", "A PNG of the screen (560x384).", {"path": {"type": "string", "description": "also save it here"}}),
    ("type_text", "Type text (\\n = RETURN). The //e starts with Caps Lock on: letters come out upper case "
                  "unless typed lower case. 6 frames a key. Waits until typed.", {"text": {"type": "string"}}, ["text"]),
    ("press_key", "Press one key: RETURN ESC TAB BACKSPACE DELETE LEFT RIGHT UP DOWN SPACE, a character, "
                  "or CTRL-x (CTRL-RESET: use reset).", {"key": {"type": "string"}, "frames": {"type": "integer"}}, ["key"]),
    ("joystick", "Hold the joystick (paddles 0/1): left right up down upleft upright downleft downright center.",
     {"direction": {"type": "string"}, "frames": {"type": "integer"}}, ["direction"]),
    ("button", "Hold paddle button 0 (Open Apple) or 1 (Closed Apple).",
     {"button": {"type": "integer"}, "frames": {"type": "integer"}}),
    ("run_frames", "Run N frames (60 = 1 s), then stop.", {"frames": {"type": "integer"}}),
    ("wait_for_stop", "Wait until a breakpoint stops the machine.", {"timeout_ms": {"type": "integer"}}),
    ("continue", "Let the stopped machine run on.", {}),
    ("pause", "Stop between two instructions.", {}),
    ("step", "While stopped: into (count instructions), over (a JSR/BRK as one), out (to the RTS/RTI).",
     {"count": {"type": "integer"}, "mode": {"type": "string", "enum": ["into", "over", "out"]}}),
    ("registers", "A X Y P SP PC, flags, cycles, scanline, frame.", {}),
    ("set_register", "Set a register or flag while stopped (a x y p sp pc, cf zf if df bf vf nf).",
     {"name": {"type": "string"}, "value": ADDR}, ["name", "value"]),
    ("read_memory", "A hex dump as the CPU sees it now, or of a bank (aux:$0400). Never touches soft switches.",
     {"addr": ADDR, "length": {"type": "integer"}, "bank": BANK}, ["addr"]),
    ("write_memory", "Write bytes (RAM takes them, ROM ignores them).",
     {"addr": ADDR, "data": {"type": "string", "description": "hex, e.g. 'a9 00 60'"}, "bank": BANK},
     ["addr", "data"]),
    ("disassemble", "Disassemble 65C02 code with labels (default at the PC).",
     {"addr": ADDR, "count": {"type": "integer"}}),
    ("breakpoint", "Breakpoints: add (kind exec / read / write, addr or range lo-hi, optional condition in the "
                   "console's syntax, e.g. 'a == $8D' or for read/write 'value == 0'), del (addr or number), "
                   "clear, list. Read/write breakpoints also catch soft switches ($C030 = the speaker).",
     {"action": {"type": "string", "enum": ["add", "del", "clear", "list"]}, "addr": ADDR,
      "kind": {"type": "string", "enum": ["exec", "read", "write"]}, "condition": {"type": "string"},
      "watch": {"type": "string", "description": "read:ADDR or write:ADDR, the same as addr with kind; write: at a soft "
                                                      "switch that reading switches too ($C030, $C050-$C05F, $C080-$C08F) stops at both"}}),
    ("trace", "The instruction trace: on, off, clear, or show the last count instructions (cycle, line, "
              "registers).", {"action": {"type": "string", "enum": ["on", "off", "clear", "show"]},
                             "count": {"type": "integer"}}),
    ("machine", "io: soft switches, slots and memory map; video: mode and switches; fujinet: the SmartPort "
                "link (requests, replies, timeouts); bank: the memory banks; log: FujiNet's console log.",
     {"what": {"type": "string", "enum": ["io", "video", "fujinet", "bank", "log"]}}),
    ("chips", "The soft switches with their meaning (JSON): picture, memory banks, ROMs, speaker. Nothing in $C000-$CFFF is touched.", {}),
    ("load_labels", "Load cc65's label file (cl65 -Ln NAME.lbl); default: the one make mcp found next to the disk.",
     {"path": {"type": "string"}}),
    ("freeze", "Save the whole machine in a file: memory with all banks, registers, switches, cards, the picture's position. It "
               "stays running or stopped as it is. Not in it: disks and what FujiNet does (open connections).",
     {"path": {"type": "string", "description": "full path (default: the kit's build/mcp/freeze.a2state)"}}),
    ("restore", "Bring back what freeze saved, also in an a2ctl started later. Breakpoints stay as they are now; FujiNet's "
                "SmartPort link is made anew (a few seconds).", {"path": {"type": "string", "description": "the file freeze wrote"}}),
    ("start_program", "Power off and on with a disk (default make mcp's DISK; a path is copied onto the SD "
                      "card) and stop at break_at (default _main; '' = don't stop). ProDOS boots in ~7 s.",
     {"disk": {"type": "string"}, "break_at": {"type": "string"}, "labels": {"type": "string"}}),
    ("monitor", "Any command of FujiNet Go's debugger console ('help' lists them: find, watch, print, "
                "save, video colours, scanline, runto ...).", {"command": {"type": "string"}}, ["command"]),
    ("reset", "Ctrl-Reset (cold: power cycle).", {"cold": {"type": "boolean"}}),
    ("quit", "Close a2ctl (the machine).", {}),
]


def tool_list():
    out = []
    for t in TOOLS:
        schema = {"type": "object", "properties": t[2]}
        if len(t) > 3:
            schema["required"] = t[3]
        out.append({"name": t[0], "description": t[1], "inputSchema": schema})
    return out


def main():
    s = Session()
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue
        if method == "initialize":
            res = {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTO),
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "apple2", "version": "0.1"},
                   "instructions": "Enhanced Apple //e with FujiNet in FujiNet Go's core. "
                                   "Start it first: make mcp [DISK=image.po] [MCP_HIDDEN=1] in the kit."}
        elif method == "tools/list":
            res = {"tools": tool_list()}
        elif method == "tools/call":
            p = msg.get("params", {})
            fn = getattr(s, "t_" + p.get("name", ""), None)
            try:
                if fn is None:
                    raise Error(f"unknown tool {p.get('name')}")
                r = fn(**(p.get("arguments") or {}))
                content = r if isinstance(r, list) else [{"type": "text", "text": r}]
                res = {"content": content}
            except Error as e:
                res = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            except Exception as e:      # a tool must not end the server
                res = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
        elif method == "ping":
            res = {}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": method}}),
                  flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}), flush=True)


if __name__ == "__main__":
    main()
