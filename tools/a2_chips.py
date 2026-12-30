"""The //e's soft switches with their meaning (a2_mcp.py's tool "chips"): the picture, the memory banks, the ROMs, the speaker.

Everything comes from FujiNet Go's debugger console ("io", "video"): no address in $C000-$CFFF is touched, a read there would switch.
A //e has no register to write a value into: an access to one address switches off, to the next one on.
Addresses: Apple IIe Technical Reference Manual PDF p.63 (display), 77 (speaker), 120-122 (auxiliary memory)."""
import re

# name -> (address for off, for on, a read switches too). $C000-$C00F: a read there is the keyboard
SWITCHES = {"80STORE": (0xC000, 0xC001, False), "RAMRD": (0xC002, 0xC003, False), "RAMWRT": (0xC004, 0xC005, False), "INTCXROM": (0xC006, 0xC007, False),
            "ALTZP": (0xC008, 0xC009, False), "SLOTC3ROM": (0xC00A, 0xC00B, False), "80COL": (0xC00C, 0xC00D, False), "ALTCHAR": (0xC00E, 0xC00F, False),
            "TEXT": (0xC050, 0xC051, True), "MIXED": (0xC052, 0xC053, True), "PAGE2": (0xC054, 0xC055, True), "HIRES": (0xC056, 0xC057, True),
            "DHIRES": (0xC05F, 0xC05E, True)}
SPEAKER, CARD = 0xC030, (0xC080, 0xC08F)


def reads_too(a):
    """an access that reads does the same as one that writes"""
    return a == SPEAKER or CARD[0] <= a <= CARD[1] or any(a in s[:2] for s in SWITCHES.values() if s[2])


def hit(kind, a):
    """what an access did: "PAGE2 is switched on" """
    if a == SPEAKER:
        return "the speaker clicks"
    if CARD[0] <= a <= CARD[1]:
        return "the bank-switched memory is switched"
    if kind == "read" and not reads_too(a):
        return ""
    return next((f"{n} is switched {'on' if a == s[1] else 'off'}" for n, s in SWITCHES.items() if a in s[:2]), "")


def switch(name, on, means, **more):
    a = SWITCHES[name][:2]
    return {"name": name, "address": f"${min(a):04X}", "last": f"${max(a):04X}", "value": "on" if on else "off", "means": means,
            "title": f"off: ${a[0]:04X}, on: ${a[1]:04X}" + (", reading or writing" if SWITCHES[name][2] else ", writing"), **more}


def chips(io, video):
    on = {n: v == "on" for n, v in re.findall(r"(\w+)\s+(on|off)\b", io)}
    on["DHIRES"] = bool(re.search(r"^DHIRES\s+on\b", video, re.M))
    mode = re.search(r"^Mode\s+(.+?)\s*$", video, re.M)
    beam = re.search(r"^Beam\s+line (\d+)", video, re.M)
    card = re.search(r"^\s*LC\s+(.+?)\s*$", io, re.M)
    store, text, page2 = on["80STORE"], on["TEXT"], on["PAGE2"]
    shape = "double hi-res" if on["HIRES"] and on["DHIRES"] and on["80COL"] else "hi-res" if on["HIRES"] else "lo-res"
    picture = [
        switch("TEXT", text, "text" if text else f"graphics: {shape}"),
        switch("MIXED", on["MIXED"], "no effect: all text" if text else "4 lines of text at the bottom" if on["MIXED"] else "graphics on the whole screen"),
        switch("PAGE2", page2, ("the CPU sees the auxiliary memory in page 1, the picture stays" if page2 else "the CPU sees the main memory in page 1") if store
               else "page 2: text at $0800, hi-res at $4000" if page2 else "page 1: text at $0400, hi-res at $2000"),
        switch("HIRES", on["HIRES"], ("hi-res graphics" if on["HIRES"] else "lo-res graphics") + (", not seen: TEXT is on" if text else "")),
        switch("80COL", on["80COL"], "80 columns" if on["80COL"] else "40 columns"),
        switch("ALTCHAR", on["ALTCHAR"], "inverse lower case and MouseText" if on["ALTCHAR"] else "flashing capitals, no inverse lower case"),
        switch("DHIRES", on["DHIRES"], "double hi-res, together with HIRES and 80COL" if on["DHIRES"] else "graphics of normal width")]
    if mode:
        picture.insert(0, {"name": "Mode", "address": "", "value": "", "means": mode[1], "read": True, "title": "what the switches below make together"})
    if beam:
        picture.append({"name": "Line", "address": "", "value": beam[1], "means": "the beam draws this line" if int(beam[1]) < 192 else "the beam is below the picture",
                        "read": True, "title": "where the beam is now, of 262 lines, as the emulator counts"})
    memory = [
        switch("80STORE", store, "PAGE2 chooses main or auxiliary memory for the screen" if store else "PAGE2 chooses the page that is shown"),
        switch("RAMRD", on["RAMRD"], f"$0200-$BFFF is read from the {'auxiliary' if on['RAMRD'] else 'main'} memory"),
        switch("RAMWRT", on["RAMWRT"], f"$0200-$BFFF is written to the {'auxiliary' if on['RAMWRT'] else 'main'} memory"),
        switch("ALTZP", on["ALTZP"], f"zero page, stack and $D000-$FFFF RAM: {'auxiliary' if on['ALTZP'] else 'main'} memory")]
    if card:
        memory.append({"name": "LC", "address": f"${CARD[0]:04X}", "last": f"${CARD[1]:04X}", "value": "RAM" if "read RAM" in card[1] else "ROM",
                       "means": f"$D000-$FFFF: {card[1]}", "title": "the bank-switched memory (language card): reading or writing one of 16 addresses"})
    return [{"name": "Video", "does": "what the picture is made of", "registers": picture},
            {"name": "Memory", "does": "main or auxiliary memory, RAM or ROM", "registers": memory},
            {"name": "ROM and speaker", "does": "the slots' ROMs, and sound", "registers": [
                switch("INTCXROM", on["INTCXROM"], "$C100-$CFFF is the //e's own ROM" if on["INTCXROM"] else "$C100-$CFFF are the ROMs of the cards"),
                switch("SLOTC3ROM", on["SLOTC3ROM"], "$C300 is the ROM of the card in slot 3" if on["SLOTC3ROM"] else "$C300 is the //e's 80-column ROM"),
                {"name": "SPKR", "address": f"${SPEAKER:04X}", "value": "", "means": "every access moves the speaker once: a click",
                 "title": "it has no value: a tone is many accesses"}]}]
