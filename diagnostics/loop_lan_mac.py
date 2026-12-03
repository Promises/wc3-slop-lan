"""Method-A LOOP-as-LAN injector for the macOS Warcraft III client (3.0.x), driven by lldb.

Gives a client at the login screen (no sign-in) a LOOP provider whose NetConnect does a real TCP
connect to our slop host instead of looking in-process, then lists the host's game, so two such
clients join over TCP = LAN, 0 accounts. Sites come from loop_lan_sites.py (by signature, per build);
this file is the runtime half. Build this up in steps: probe (read-only) first, then inject.

  sudo-free: lldb attaches as you (SIP debugging restrictions off).
  lldb -b -o "command script import diagnostics/loop_lan_mac.py" -o "process attach --pid <pid>" \
       -o "script loop_lan_mac.probe(lldb.debugger)"
"""
import os
import struct

import lldb

# Where the clean LTCP NetConnect lives in the 3.0.0 macOS archive (its two calls get relinked to the
# running build's parse_addr/tcp_connect). 80 position-independent bytes; E8 rel32 at +0x22 and +0x39.
# The archive's binary (".../Warcraft III.app/Contents/MacOS/Warcraft III"), from $WC3_300_MACOS: not
# shipped (Blizzard's code), each machine supplies its own.
LTCP_ARCHIVE = os.environ.get("WC3_300_MACOS", "")
SHIM_OFF, SHIM_LEN = 0x112d460, 0x50  # file offset (vmaddr 0x10112d460 - base), length
CALL_PARSE, CALL_TCP = 0x22, 0x39     # offsets of the two E8 calls within the shim

# 3.0.1.24371 sites (static, preferred base 0x100000000), from loop_lan_sites.py --json.
SITES_24371 = {
    "loop_vtable": 0x102249910, "net_connect": 0x10113a720, "net_listen": 0x10113a7d0,
    "parse_addr": 0x101b41490, "tcp_connect": 0x101b407d0, "add_or_update": 0x101113b70,
    "get_service": 0x1000cfdf0, "net_global": 0x102456fa8, "provider_list": 0x102295978,
}
BASE = 0x100000000


def _slide(target):
    """Runtime load base of the main binary minus its preferred base."""
    header = target.GetModuleAtIndex(0).GetObjectFileHeaderAddress()
    return header.GetLoadAddress(target) - BASE


def _read(process, addr, n):
    err = lldb.SBError()
    data = process.ReadMemory(addr, n, err)
    return data if err.Success() else None


def find_webui(debugger):
    """The game's own webui address 'port:guid', from the formatted URL in its memory (what the
    activator scans for). Returns (port, guid) or None."""
    process = debugger.GetSelectedTarget().GetProcess()
    needle = b"/webui/index.html?guid="
    regions = process.GetMemoryRegions()
    region = lldb.SBMemoryRegionInfo()
    import re
    for i in range(regions.GetSize()):
        regions.GetMemoryRegionAtIndex(i, region)
        if not region.IsReadable() or region.GetRegionEnd() - region.GetRegionBase() > 0x4000000:
            continue
        data = _read(process, region.GetRegionBase(), region.GetRegionEnd() - region.GetRegionBase())
        if not data or needle not in data:
            continue
        for m in re.finditer(rb"http://127\.0\.0\.1:(\d+)/webui/index\.html\?guid=(\d+)", data):
            return int(m.group(1)), int(m.group(2))
    return None


def find_provider(debugger):
    """Addresses of live objects whose first word is the LOOP provider vtable (the LOOP provider
    instances). Scans readable heap regions."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    slide = _slide(target)
    want = struct.pack("<Q", SITES_24371["loop_vtable"] + slide)
    regions = process.GetMemoryRegions()
    region = lldb.SBMemoryRegionInfo()
    found = []
    for i in range(regions.GetSize()):
        regions.GetMemoryRegionAtIndex(i, region)
        base, end = region.GetRegionBase(), region.GetRegionEnd()
        if not region.IsReadable() or not region.IsWritable() or end - base > 0x8000000:
            continue  # heap objects are read+write
        data = _read(process, base, end - base)
        if not data:
            continue
        off = 0
        while True:
            j = data.find(want, off)
            if j < 0:
                break
            found.append(base + j)  # the object starts at its vptr
            off = j + 8
    print("LOOP provider objects: %s" % ([hex(a) for a in found] or "none"))
    return found, slide


def webui(debugger):
    got = find_webui(debugger)
    print("webui %s" % ("%d:%d" % got if got else "not found"))
    return got


def _shim_for(slide, site):
    """The 80-byte LTCP NetConnect from the archive, with its two calls relinked to the running
    build's parse_addr/tcp_connect for a shim placed at runtime address `site`."""
    if not LTCP_ARCHIVE:
        raise RuntimeError("set WC3_300_MACOS to the Warcraft III 3.0.0.24268 macOS binary")
    with open(LTCP_ARCHIVE, "rb") as f:
        f.seek(SHIM_OFF)
        shim = bytearray(f.read(SHIM_LEN))
    assert shim[CALL_PARSE] == 0xE8 and shim[CALL_TCP] == 0xE8, "shim calls moved"
    for off, target in ((CALL_PARSE, SITES_24371["parse_addr"]), (CALL_TCP, SITES_24371["tcp_connect"])):
        rel = (target + slide) - (site + off + 5)
        shim[off + 1:off + 5] = struct.pack("<i", rel)
    # Zero data(r8)/len(r9d) just before the tcp_connect call. The 3.0.1 connect call site (0x101134131)
    # sets only prov/addr/&local; r8/r9 are stale there, and tcp_connect copies an initial payload only
    # when data!=0 && len!=0 — a LAN join has none, so force both to 0. 3-byte-for-3-byte, in place:
    # 0x33 `4d 89 f8` mov r8,r15 -> `45 31 c0` xor r8d,r8d ; 0x36 `45 89 f1` mov r9d,r14d -> `45 31 c9`.
    assert bytes(shim[0x33:0x39]) == bytes.fromhex("4d89f84589f1"), "shim data/len setup moved"
    shim[0x33:0x36] = bytes.fromhex("4531c0")
    shim[0x36:0x39] = bytes.fromhex("4531c9")
    return bytes(shim)


def _write(process, addr, data):
    err = lldb.SBError()
    n = process.WriteMemory(addr, data, err)
    return err.Success() and n == len(data)


def write_shim(debugger):
    """Step A: allocate RX memory, write the relinked shim, verify the two call targets. No behavior
    change yet (nothing points at the shim). Returns the shim address."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    slide = _slide(target)
    err = lldb.SBError()
    # RWX so we can write then execute; small block, the vtable copy goes after it later
    site = process.AllocateMemory(0x400, lldb.ePermissionsReadable | lldb.ePermissionsWritable |
                                  lldb.ePermissionsExecutable, err)
    if not err.Success():
        print("alloc failed:", err.GetCString()); return None
    shim = _shim_for(slide, site)
    if not _write(process, site, shim):
        print("write failed"); return None
    back = _read(process, site, SHIM_LEN)
    ok = back == shim
    # decode the two rel32s back to absolute, confirm they hit parse_addr / tcp_connect
    pa = site + CALL_PARSE + 5 + struct.unpack_from("<i", back, CALL_PARSE + 1)[0]
    tc = site + CALL_TCP + 5 + struct.unpack_from("<i", back, CALL_TCP + 1)[0]
    print("shim @ %#x  bytes-match=%s" % (site, ok))
    print("  call+0x22 -> %#x  (parse_addr want %#x) %s" % (pa, SITES_24371["parse_addr"] + slide,
          "OK" if pa == SITES_24371["parse_addr"] + slide else "WRONG"))
    print("  call+0x39 -> %#x  (tcp_connect want %#x) %s" % (tc, SITES_24371["tcp_connect"] + slide,
          "OK" if tc == SITES_24371["tcp_connect"] + slide else "WRONG"))
    return site


SLOTS = 0x34   # loop_slots from the deriver
NETCONNECT_SLOT = 0x80 // 8


def _sockaddr_in(ip, port):
    """The 16-byte BSD sockaddr_in the join's NetConnect address must point to. parse_addr
    (0x101b41490) reads [addr+2] = port (big-endian u16) and [addr+4] = IPv4 (u32, network order) and
    passes them straight to tcp_connect — i.e. a struct sockaddr_in, NOT an 'ip:port' string:
        sin_len=16, sin_family=AF_INET(2), sin_port=htons(port), sin_addr=inet(ip), 8 zero bytes."""
    import socket
    return (struct.pack("<BB", 16, socket.AF_INET) + struct.pack(">H", port) +
            socket.inet_aton(ip) + b"\x00" * 8)


def inject_provider(debugger):
    """Steps A+B: write the shim, copy the LOOP vtable with the NetConnect slot -> shim, and point
    the live LOOP provider at the copy. Its NetConnect now does a real TCP connect. Verifies each
    write; nothing calls NetConnect until a join, so the login client is left running."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    slide = _slide(target)
    providers, _ = find_provider(debugger)
    if not providers:
        print("no LOOP provider — send InitializeLocalNetProvider first"); return None
    provider = providers[0]
    err = lldb.SBError()
    block = process.AllocateMemory(0x400, lldb.ePermissionsReadable | lldb.ePermissionsWritable |
                                   lldb.ePermissionsExecutable, err)
    if not err.Success():
        print("alloc failed:", err.GetCString()); return None
    shim, vt_copy = block, block + 0x80
    if not _write(process, shim, _shim_for(slide, shim)):
        print("shim write failed"); return None
    # copy the original vtable's slots, then override the NetConnect slot
    orig = _read(process, SITES_24371["loop_vtable"] + slide, SLOTS * 8)
    if not orig or not _write(process, vt_copy, orig):
        print("vtable copy failed"); return None
    if not _write(process, vt_copy + NETCONNECT_SLOT * 8, struct.pack("<Q", shim)):
        print("slot override failed"); return None
    # point the provider at the copy
    old_vptr = struct.unpack("<Q", _read(process, provider, 8))[0]
    if not _write(process, provider, struct.pack("<Q", vt_copy)):
        print("vptr swap failed"); return None
    now = struct.unpack("<Q", _read(process, provider, 8))[0]
    nc = struct.unpack("<Q", _read(process, vt_copy + NETCONNECT_SLOT * 8, 8))[0]
    print("provider %#x vptr %#x -> %#x (copy)  %s" % (provider, old_vptr, now, "OK" if now == vt_copy else "WRONG"))
    print("  copy NetConnect slot -> %#x (shim %#x) %s" % (nc, shim, "OK" if nc == shim else "WRONG"))
    print("  other slots copied from %#x" % (SITES_24371["loop_vtable"] + slide))
    return {"provider": provider, "shim": shim, "vt_copy": vt_copy, "slide": slide}


def call(debugger, addr, args):
    """Remotely call a function in the game at runtime address `addr` with integer `args`, SysV ABI,
    and return its result (RAX, as unsigned). lldb's evaluator lays out the call — first six args in
    registers, the rest on the stack — so an 8-arg AddOrUpdateGame works. Breakpoints are ignored
    during the call and process state is saved/restored by lldb."""
    target = debugger.GetSelectedTarget()
    frame = target.GetProcess().GetSelectedThread().GetFrameAtIndex(0)
    argtypes = ",".join(["long long"] * len(args))
    arglist = ",".join("0x%xULL" % (a & 0xFFFFFFFFFFFFFFFF) for a in args)
    expr = "((long long(*)(%s))0x%xULL)(%s)" % (argtypes, addr, arglist)
    opts = lldb.SBExpressionOptions()
    opts.SetIgnoreBreakpoints(True)
    opts.SetTryAllThreads(True)
    opts.SetTimeoutInMicroSeconds(5_000_000)
    val = frame.EvaluateExpression(expr, opts)
    err = val.GetError()
    if err.Fail():
        print("call %#x(%s) failed: %s" % (addr, arglist, err.GetCString()))
        return None
    return val.GetValueAsUnsigned()


def find_netobj(debugger):
    """The game's net object, two ways, to reconcile with the connect routine's gate. (a) net_global
    holds it at the login screen; (b) the capture's selector reaches it as get_service(0xd) -> [+0x20]
    -> [+0xb8]. Prints both and the gate word [netobj+0xc78] the join's NetConnect checks."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    slide = _slide(target)
    via_global = _read(process, SITES_24371["net_global"] + slide, 8)
    via_global = struct.unpack("<Q", via_global)[0] if via_global else 0
    print("net_global -> %#x" % via_global)
    svc = call(debugger, SITES_24371["get_service"] + slide, [0xD])
    via_service = 0
    if svc:
        a = _read(process, svc + 0x20, 8)
        a = struct.unpack("<Q", a)[0] if a else 0
        b = _read(process, a + 0xB8, 8) if a else None
        via_service = struct.unpack("<Q", b)[0] if b else 0
        print("get_service(0xd) -> %#x  [+0x20] -> %#x  [+0xb8] -> %#x" % (svc, a, via_service))
    for label, netobj in (("net_global", via_global), ("service", via_service)):
        if netobj:
            gate = _read(process, netobj + 0xC78, 8)
            prov = _read(process, netobj + 0xC8E0, 4)
            print("  %s netobj %#x: gate[+0xc78]=%s provider4cc[+0xc8e0]=%s" %
                  (label, netobj,
                   "%#x" % struct.unpack("<Q", gate)[0] if gate else "?",
                   repr(prov) if prov else "?"))
    return {"net_global": via_global, "service": via_service}


def probe_global(debugger):
    """Read-only test of the global-singleton connect model (vs a dynamic AddOrUpdateGame entry).
    The connect routine 0x101134070 gets its target from 0x1000e11f0, which disassembles as a Meyers
    singleton returning a FIXED global G (static 0x102358180); the connect then uses prov=G+0x180
    (its vtable = [G+0x180]) and addr=[G+0x198], gated by [netobj+0xc78]. This calls the getter and
    reads that layout — NO writes — so we can confirm the model before touching live memory.

    If G resolves to 0x102358180+slide and reads back sanely, the join can be driven by writing
    [G+0x180]=shim-vtable-copy, [G+0x198]=sockaddr_in ptr, setting the gate, and calling 0x101134070
    with rdi=&netobj — no entry construction, no AddOrUpdateGame, no infoStruct."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    slide = _slide(target)
    print("slide = %#x" % slide)
    err = lldb.SBError()
    scratch = process.AllocateMemory(0x60, lldb.ePermissionsReadable | lldb.ePermissionsWritable, err)
    if not err.Success():
        print("alloc failed:", err.GetCString()); return None
    _write(process, scratch, b"\x00" * 0x60)  # two empty libc++ std::strings (getter's ctor args)
    G = call(debugger, 0x1000e11f0 + slide, [scratch, scratch + 0x30])
    if not G:
        print("getter 0x1000e11f0 call failed"); return None
    want = 0x102358180 + slide
    print("getter 0x1000e11f0 -> G = %#x (static %#x) %s" %
          (G, G - slide, "OK matches 0x102358180" if G == want else "UNEXPECTED (want %#x)" % want))
    prov_vt = _read(process, G + 0x180, 8)
    addr = _read(process, G + 0x198, 8)
    print("  [G+0x180] embedded-prov vtable ptr = %s" %
          ("%#x" % struct.unpack("<Q", prov_vt)[0] if prov_vt else "?"))
    print("  [G+0x198] addr ptr                 = %s" %
          ("%#x" % struct.unpack("<Q", addr)[0] if addr else "?"))
    netraw = _read(process, SITES_24371["net_global"] + slide, 8)
    netobj = struct.unpack("<Q", netraw)[0] if netraw else 0
    print("  netobj (net_global) = %#x" % netobj)
    if netobj:
        gate = _read(process, netobj + 0xC78, 8)
        print("  gate [netobj+0xc78] = %s (join NetConnect is skipped while this is 0)" %
              ("%#x" % struct.unpack("<Q", gate)[0] if gate else "?"))
    return {"G": G, "netobj": netobj, "slide": slide}


def method_a_global(debugger, ip="127.0.0.1", port=63712):
    """Step C via the fixed global connect-target (model confirmed by probe_global 2026-10-20):
      - resolve the singleton G (0x1000e11f0) and netobj (net_global);
      - allocate RWX; write the relinked+data/len-safe TCP shim; copy the embedded provider's current
        vtable (from [G+0x180]) with slot +0x80 -> shim;
      - set [G+0x180] = the vtable copy and [G+0x198] = a sockaddr_in for the slop host; the gate
        [netobj+0xc78] is already nonzero at a login client (verified, set only if somehow 0);
      - fire the connect routine 0x101134070 with rdi -> a cell holding netobj.
    After this returns, detaching lets the net event loop complete the connect to the slop host."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    slide = _slide(target)
    rwx = lldb.ePermissionsReadable | lldb.ePermissionsWritable | lldb.ePermissionsExecutable
    rw = lldb.ePermissionsReadable | lldb.ePermissionsWritable
    err = lldb.SBError()
    scratch = process.AllocateMemory(0x60, rw, err)
    if not err.Success():
        print("alloc(scratch) failed:", err.GetCString()); return None
    _write(process, scratch, b"\x00" * 0x60)
    G = call(debugger, 0x1000e11f0 + slide, [scratch, scratch + 0x30])
    if not G:
        print("singleton getter failed"); return None
    netraw = _read(process, SITES_24371["net_global"] + slide, 8)
    netobj = struct.unpack("<Q", netraw)[0] if netraw else 0
    if not netobj:
        print("no netobj at net_global"); return None
    gate = struct.unpack("<Q", _read(process, netobj + 0xC78, 8))[0]
    print("G = %#x  netobj = %#x  gate[+0xc78] = %#x" % (G, netobj, gate))

    block = process.AllocateMemory(0x600, rwx, err)
    if not err.Success():
        print("alloc(block) failed:", err.GetCString()); return None
    shim, vt_copy, sa, cell = block, block + 0x200, block + 0x400, block + 0x420
    if not _write(process, shim, _shim_for(slide, shim)):
        print("shim write failed"); return None
    cur_vt = struct.unpack("<Q", _read(process, G + 0x180, 8))[0]
    orig = _read(process, cur_vt, SLOTS * 8)
    if not orig or not _write(process, vt_copy, orig):
        print("vtable copy failed"); return None
    if not _write(process, vt_copy + NETCONNECT_SLOT * 8, struct.pack("<Q", shim)):
        print("NetConnect slot override failed"); return None
    _write(process, sa, _sockaddr_in(ip, port))
    _write(process, cell, struct.pack("<Q", netobj))
    _write(process, G + 0x180, struct.pack("<Q", vt_copy))
    _write(process, G + 0x198, struct.pack("<Q", sa))
    if gate == 0:
        _write(process, netobj + 0xC78, struct.pack("<Q", 1))
        print("  gate was 0 -> set to 1")
    v1 = struct.unpack("<Q", _read(process, G + 0x180, 8))[0]
    v2 = struct.unpack("<Q", _read(process, G + 0x198, 8))[0]
    nc = struct.unpack("<Q", _read(process, vt_copy + NETCONNECT_SLOT * 8, 8))[0]
    print("  [G+0x180] = %#x (vt_copy %s) ; [G+0x198] = %#x (sa %s) ; vt[+0x80] = %#x (shim %s)" % (
        v1, "OK" if v1 == vt_copy else "WRONG", v2, "OK" if v2 == sa else "WRONG",
        nc, "OK" if nc == shim else "WRONG"))
    print("firing connect 0x101134070(rdi=&netobj) -> TCP connect to %s:%d" % (ip, port))
    r = call(debugger, 0x101134070 + slide, [cell])
    print("connect routine returned %s (detach now lets the event loop finish the connect)" %
          ("%#x" % r if r is not None else "None"))
    return {"G": G, "netobj": netobj, "shim": shim, "vt_copy": vt_copy, "sa": sa, "slide": slide}


def probe(debugger, build="24371"):
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    sites = SITES_24371
    slide = _slide(target)
    print("slide = %#x" % slide)
    # the registered-provider list head, and the global net object pointer, at the login screen
    for name in ("provider_list", "net_global", "loop_vtable"):
        rt = sites[name] + slide
        val = _read(process, rt, 8)
        print("%-14s static %#x  runtime %#x  ->  %s" %
              (name, sites[name], rt, "%#x" % struct.unpack("<Q", val)[0] if val else "unreadable"))
    # provider_list is a linked list; the first entry (if any) is a provider object; its [+0] is a vptr
    head = _read(process, sites["provider_list"] + slide, 8)
    if head:
        first = struct.unpack("<Q", head)[0]
        print("provider_list head -> %#x" % first)
        if first:
            vptr = _read(process, first, 8)
            print("  first provider vptr -> %s (loop_vtable runtime = %#x)" %
                  ("%#x" % struct.unpack("<Q", vptr)[0] if vptr else "?", sites["loop_vtable"] + slide))
