#!/usr/bin/env python3
"""Vehicle side of the I-Bus for the emulated RoadRunner (RR) unit, BMWC01S (E83, board monitor, no OEM GPS model).

Part of mk4emu; home: the mk4-nav-re project of karpilin.

  live run, closed loop (emulator started with --bus-sock 8378):
      vehicle_sim.py --port 8378 --scenario start
      vehicle_sim.py --port 8378 --scenario idle --interactive      (commands on stdin, see CMDS)
  batch run, open loop (file for the emulator option --bus-script):
      vehicle_sim.py --script out.bus --scenario obc --seconds 40

Frames carry no checksum here; both transports let the emulator append it. Times are milliseconds of emulated time.
The commands and payloads were read from the firmware module recv_csi and checked in the emulator.
"""
import argparse, heapq, itertools, select, socket, sys, time

IKE, GT, LCM, BMBT, RAD, TEL, IHKA, DSP = 0x80, 0x3B, 0xD0, 0xF0, 0x68, 0xC8, 0x5B, 0x6A
GPS, DIA, GLO, LOC = 0x7F, 0x3F, 0xBF, 0xFF
IBUS = 1                                            # emulator line of the I-Bus
NAMES = {'ike': IKE, 'lcm': LCM, 'bmbt': BMBT, 'rad': RAD, 'tel': TEL, 'ihka': IHKA, 'dsp': DSP}
LANG = {'de': 0, 'gb': 1, 'us': 2, 'it': 3, 'es': 4, 'jp': 5, 'fr': 6, 'ca': 7, 'au': 8}   # CO_IKE_COUNTRY
KEYS = {'menu': 0x34, 'push': 0x05, 'phone': 0x08, 'eject': 0x24, 'clock': 0x07, 'mode': 0x23, 'power': 0x06}
CMDS = 'ign N | speed KMH | gear p|r|n|d | lights on|off | temp C | lang xx | clock HH MM | date D M Y | key NAME | turn +-N | send HEX | quit'


def frame(src, dst, *data):
    b = bytes(data)
    return bytes((src, len(b) + 2, dst)) + b


class Vehicle:
    """State model. on_frame() answers the unit, tick() emits what a car sends by itself; both return frames."""

    def __init__(self, present=('ike', 'lcm', 'bmbt', 'rad'), language='gb', cluster=0x0A, wide=False):
        self.present = {NAMES[p] for p in present}
        self.ignition = 0
        self.speed = 0.0
        self.rpm = 0
        self.gear = 'p'
        self.handbrake = True
        self.lights = False
        self.dimmer = 0xFE                          # sent as LCM 5C; the unit ignores that command
        self.outside, self.coolant = 12.5, 20
        self.clock, self.date = (10, 42), (24, 12, 2008)
        self.language, self.cluster = language, cluster
        self.monitor = 0x30 if wide else 0          # bits 4 and 5 of the board monitor's 02: a 16:9 one; the unit looks at every 02
        self.units = (0x00, 0x00, 0x00)             # bytes 2-4 of 0x15; 0 = 24 h, C, km, l/100
        self.range_km, self.cons1, self.cons2, self.avg = 312, 8.4, 9.1, 54.3
        self.odometer = 123456
        self._next = {}
        self._started = False

    # ---- frames ----
    def msg_ignition(self): return frame(IKE, GLO, 0x11, {0: 0, 1: 1, 2: 3, 3: 7}[self.ignition])
    def msg_region(self): return frame(IKE, GLO, 0x15, self.cluster << 4 | LANG[self.language], *self.units)
    def msg_speed(self): return frame(IKE, GLO, 0x18, min(254, round(self.speed / 2)), min(255, round(self.rpm / 100)))
    def msg_temps(self): return frame(IKE, GLO, 0x19, round(self.outside) & 0xFF, round(self.coolant) & 0xFF, 0)

    def msg_sensors(self):                          # not handled by this firmware, kept for bus realism
        gear = {'p': 0xB0, 'r': 0x10, 'n': 0x70, 'd': 0x80}[self.gear]
        return frame(IKE, GLO, 0x13, int(self.handbrake), gear | (1 if self.rpm else 0), 0)

    def msg_lights(self): return frame(LCM, GLO, 0x5B, 0x03 if self.lights else 0x00, 0, 0, 0)
    def msg_dimmer(self): return frame(LCM, GLO, 0x5C, self.dimmer if self.lights else 0xFF, 0)

    def obc_text(self, prop):
        return {0x01: '%02d:%02d  ' % self.clock, 0x02: '%02d.%02d.%04d' % self.date, 0x03: '%+.1f' % self.outside,
                0x04: '%.1f' % self.cons1, 0x05: '%.1f' % self.cons2, 0x06: '%d' % self.range_km,
                0x0A: '%.1f' % self.avg}.get(prop, '---')

    def msg_obc(self, prop): return frame(IKE, LOC, 0x24, prop, 0, *self.obc_text(prop).encode('latin-1'))
    def msg_flags(self): return frame(IKE, LOC, 0x2A, 0x00, 0x00)      # no limit, code, timer or aux heating active

    # ---- reactions ----
    def on_frame(self, f):
        if len(f) < 4: return []
        src, dst, cmd, d = f[0], f[2], f[3], f[4:f[1] + 1]
        if src not in (GT, GPS): return []
        out = []
        if cmd == 0x01 and dst in self.present:                          # presence poll
            out.append(frame(dst, LOC, 0x02, self.monitor if dst == BMBT else 0))
        elif dst == IKE and IKE in self.present:
            if cmd == 0x10: out.append(self.msg_ignition())
            elif cmd == 0x14: out.append(self.msg_region())
            elif cmd == 0x12: out.append(self.msg_sensors())
            elif cmd == 0x1D: out.append(self.msg_temps())
            elif cmd == 0x16: out.append(frame(IKE, GLO, 0x17, *self.odometer.to_bytes(3, 'little'), 0, 0, 0, 0))
            elif cmd == 0x15 and len(d) >= 4:                            # the unit changed language or units
                self.language = next((k for k, v in LANG.items() if v == d[0] & 15), self.language)
                self.units = tuple(d[1:4])
                out.append(self.msg_region())
            elif cmd == 0x40 and len(d) >= 3: out += self.set_obc(d)
            elif cmd == 0x41 and len(d) >= 2:                            # 01 = text wanted, 02 = status wanted
                if d[1] & 1: out.append(self.msg_obc(d[0]))
                if d[1] & 2: out.append(self.msg_flags())
        elif dst == LCM and cmd == 0x5A and LCM in self.present: out.append(self.msg_lights())
        elif dst == RAD and cmd == 0x45 and RAD in self.present: pass    # screen mode accepted, no answer is awaited
        return out

    def set_obc(self, d):
        if d[0] == 0x01: self.clock = (d[1] & 0x7F, d[2])
        elif d[0] == 0x02 and len(d) >= 4: self.date = (d[1], d[2] & 0x7F, 2000 + d[3])
        return [self.msg_obc(d[0])]

    # ---- unsolicited traffic ----
    def announce(self): return [frame(m, LOC, 0x02, 0x01 | (self.monitor if m == BMBT else 0)) for m in sorted(self.present - {IKE})] + (
        [frame(IKE, GLO, 0x02, 0x01)] if IKE in self.present else [])

    def due(self, name, now, period):
        if now < self._next.get(name, 0): return False
        self._next[name] = now + period
        return True

    def tick(self, now):
        out = []
        if not self._started:
            self._started = True
            out += self.announce()
        ike, lcm = IKE in self.present, LCM in self.present
        if self.ignition:
            if ike and self.due('speed', now, 1000 if self.speed or self.rpm else 5000): out.append(self.msg_speed())
            if ike and self.due('ign', now, 10000): out.append(self.msg_ignition())
            if ike and self.due('temps', now, 15000): out.append(self.msg_temps())
            if ike and self.due('sensors', now, 10000): out.append(self.msg_sensors())
            if ike and self.due('clock', now, 60000): out += [self.msg_obc(1), self.msg_obc(2), self.msg_obc(3)]
            if lcm and self.due('lights', now, 10000): out.append(self.msg_lights())
        return out

    # ---- driver ----
    def set_ignition(self, n):
        self.ignition = n
        self._next.pop('speed', None)
        if n < 2: self.rpm = self.speed = 0
        return [self.msg_ignition(), self.msg_region()] if n else [self.msg_ignition()]

    def set_speed(self, kmh):
        self.speed, self.rpm, self.handbrake = kmh, max(700, 35 * kmh), False
        if kmh and self.gear in 'pn': self.gear = 'd'
        return [self.msg_sensors(), self.msg_speed()]

    def set_gear(self, g):
        self.gear = g
        return [self.msg_sensors()]

    def set_lights(self, on):
        self.lights = on
        return [self.msg_lights(), self.msg_dimmer()]


def key(name):
    """Press and release. MENU goes to the local broadcast address, the knob to the navigation computer."""
    c = KEYS[name]
    dst = GT if name == 'push' else RAD if name in ('mode', 'power', 'eject') else LOC
    return [(0, frame(BMBT, dst, 0x48, c)), (150, frame(BMBT, dst, 0x48, c | 0x80))]


def turn(n, step=400):
    """Single detents. Positive = clockwise: next item in a row or in the main menu. In vertical lists it is up with the factory setting
    CO_BMBT_WIDESCREEN=1 of the flash image (16:9 monitor) and down with 0 (4:3)."""
    return [(i * step, frame(BMBT, GT, 0x49, 0x81 if n > 0 else 0x01)) for i in range(abs(n))]


# ---- scenarios: lists of (ms, action); an action gets the vehicle and returns frames or (delay, frame) pairs ----
def sc_start(t=8000):
    return [(t, lambda v: v.set_ignition(1)), (t + 700, lambda v: v.set_ignition(2)), (t + 4000, lambda v: key('menu'))]


def sc_obc(t=8000): return sc_start(t) + [(t + 7000, lambda v: key('push'))]


def sc_language(t=8000, down='left'):
    """Settings page, 'Language' row (6th), next choice to the right: from English to German with the voices gb_f,d_f,gb_m. Needs voices and
    a cust_id in the flash image. `down`: the knob direction that goes down in a list, 'left' for a flash image with the factory setting
    CO_BMBT_WIDESCREEN=1, 'right' for one with 0."""
    return sc_start(t) + [(t + 7000, lambda v: turn(3)), (t + 9000, lambda v: key('push')), (t + 13000, lambda v: turn(5 if down == 'right' else -5)),
                          (t + 16000, lambda v: key('push')), (t + 18000, lambda v: turn(1)), (t + 19500, lambda v: key('push')),
                          (t + 25000, lambda v: key('menu'))]


def sc_drive(t=8000):
    s = sc_start(t)
    for i, kmh in enumerate((10, 30, 50, 50, 80, 100, 50, 20, 0)): s.append((t + 6000 + 2000 * i, lambda v, k=kmh: v.set_speed(k)))
    return s


def sc_reverse(t=8000): return sc_start(t) + [(t + 6000, lambda v: v.set_gear('r')), (t + 12000, lambda v: v.set_gear('d'))]


def sc_night(t=8000): return sc_start(t) + [(t + 7000, lambda v: v.set_lights(True))]


def sc_stop(t=8000): return sc_start(t) + [(t + 12000, lambda v: v.set_ignition(1)), (t + 13000, lambda v: v.set_ignition(0))]


SCENARIOS = {'idle': lambda: [], 'start': sc_start, 'obc': sc_obc, 'language': sc_language, 'drive': sc_drive,
             'reverse': sc_reverse, 'night': sc_night, 'stop': sc_stop}


class Agenda:
    """Time-ordered frames and actions; at most one frame per 25 ms so that the unit's receiver is not flooded."""

    def __init__(self, v, scenario):
        self.v, self.n, self.q, self.free = v, itertools.count(), [], 0
        for t, a in scenario: heapq.heappush(self.q, (t, next(self.n), a))

    def add(self, t, frames):
        for f in frames:
            d, b = f if isinstance(f, tuple) else (0, f)
            heapq.heappush(self.q, (t + d, next(self.n), b))

    def run(self, now):
        """Everything due at 'now'; yields (time, frame)."""
        self.add(now, self.v.tick(now))
        while self.q and self.q[0][0] <= now:
            t, _, x = heapq.heappop(self.q)
            if callable(x): self.add(t, x(self.v)); continue
            at = max(t, self.free); self.free = at + 25
            yield at, x


def run_script(v, scenario, path, seconds):
    """Open loop. Requests cannot be seen, so the OBC texts the unit asks for are repeated every 2 s once KL-15 is on."""
    a = Agenda(v, scenario)
    lines = []
    for now in range(2000, int(seconds * 1000), 20):
        if v.ignition == 2 and IKE in v.present and v.due('volunteer', now, 2000):
            a.add(now, [v.msg_obc(p) for p in (1, 2, 3, 4, 5, 6, 0x0A)] + [v.msg_flags()])
        lines += ['%d %d %s' % (t, IBUS, x.hex(' ')) for t, x in a.run(now)]
    with open(path, 'w') as f: f.write('\n'.join(lines) + '\n')
    print('%d frames written to %s' % (len(lines), path))


def command(v, line):
    w = line.split(); c = w[0]
    if c == 'ign': return v.set_ignition(int(w[1]))
    if c == 'speed': return v.set_speed(float(w[1]))
    if c == 'gear': return v.set_gear(w[1])
    if c == 'lights': return v.set_lights(w[1] == 'on')
    if c == 'temp': v.outside = float(w[1]); return [v.msg_temps(), v.msg_obc(3)]
    if c == 'lang': v.language = w[1] if w[1] in LANG else v.language; return [v.msg_region()]
    if c == 'clock': v.clock = (int(w[1]), int(w[2])); return [v.msg_obc(1)]
    if c == 'date': v.date = tuple(map(int, w[1:4])); return [v.msg_obc(2)]
    if c == 'key': return key(w[1])
    if c == 'turn': return turn(int(w[1]))
    if c == 'send': return [bytes.fromhex(''.join(w[1:]))]
    if c == 'quit': raise SystemExit
    raise ValueError(CMDS)


def run_socket(v, scenario, host, port, seconds, interactive, log):
    """Closed loop on the emulator's line protocol: 'T ms line hex' in, 'R line hex' out. 'N' asks for the emulated time, which
    then comes as 'N ms' every 20 ms: it stands still in a pause and may run faster than the clock. Without an answer (an older
    emulator) the time since the last line is taken from the host's clock."""
    s = socket.create_connection((host, port)); s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    a, buf, last, seen, polls, told = Agenda(v, scenario), b'', None, 0.0, 0, False
    s.sendall(b'N\n')
    print('connected; waiting for the first bus frame to learn the emulated time', flush=True)
    while True:
        r = select.select([s] + ([sys.stdin] if interactive else []), [], [], 0.02)[0]
        now = None if last is None else last if told else last + (time.monotonic() - seen) * 1000
        if s in r:
            data = s.recv(65536)
            if not data: print('emulator closed the connection'); return
            buf += data; *lines, buf = buf.split(b'\n')
            for l in lines:
                p = l.decode('latin-1').split()
                if len(p) == 2 and p[0] == 'N':
                    told = True
                    if last is not None: last = now = max(last, int(p[1]))   # the simulator begins with the first frame, not before
                    continue
                if len(p) < 4 or p[0] not in 'TR': continue
                last, seen = max(last or 0, int(p[1])) if told else int(p[1]), time.monotonic(); now = last
                if p[0] != 'T' or int(p[2]) != IBUS: continue
                f = bytes.fromhex(''.join(p[3:])); reply = v.on_frame(f)
                if len(f) > 3 and f[3] == 1: polls += 1
                if log: print('%8d  unit > %s%s' % (now, f.hex(' '), '' if not reply else '   -> ' + ' | '.join(x.hex(' ') if isinstance(x, bytes) else x[1].hex(' ') for x in reply)), flush=True)
                a.add(now + 30, reply)
        if sys.stdin in r:
            l = sys.stdin.readline()
            if not l: interactive = False
            elif l.strip() and now is not None:
                try: a.add(now, command(v, l))
                except (ValueError, IndexError, KeyError) as e: print('error: %s\n%s' % (e, CMDS))
        if now is None: continue
        for _, x in a.run(now):
            if log: print('%8d  car  > %s' % (now, x.hex(' ')), flush=True)
            s.sendall(('R %d %s\n' % (IBUS, x.hex(' '))).encode())
        if seconds and now > seconds * 1000: print('done, %d presence polls seen' % polls); return


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--port', type=int); p.add_argument('--host', default='127.0.0.1'); p.add_argument('--script')
    p.add_argument('--scenario', choices=SCENARIOS, default='start'); p.add_argument('--seconds', type=float, default=0)
    p.add_argument('--present', default='ike,lcm,bmbt,rad', help='comma list of ' + ' '.join(NAMES))
    p.add_argument('--language', choices=LANG, default='gb'); p.add_argument('--interactive', action='store_true')
    p.add_argument('--quiet', action='store_true')
    p.add_argument('--monitor', choices=('4:3', '16:9'), default='4:3', help='what the board monitor calls itself')
    p.add_argument('--ignition', type=int, choices=range(4), default=0, help='at the start, as in the command ign: 0 off, 1 KL-R, 2 KL-15, 3 start')
    p.add_argument('--list-down', choices=('right', 'left'), default='left', help='scenario language: the knob direction that goes down in a list (left: factory image, right: CO_BMBT_WIDESCREEN=0)')
    o = p.parse_args()
    v = Vehicle([x for x in o.present.split(',') if x], o.language, wide=o.monitor == '16:9'); v.ignition = o.ignition
    sc = sc_language(down=o.list_down) if o.scenario == 'language' else SCENARIOS[o.scenario]()
    if o.script: run_script(v, sc, o.script, o.seconds or 40)
    elif o.port: run_socket(v, sc, o.host, o.port, o.seconds, o.interactive, not o.quiet)
    else: p.error('give --port or --script')


if __name__ == '__main__':
    main()
