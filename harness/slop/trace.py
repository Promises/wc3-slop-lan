"""Reading back what the map library writes: the lockstep trace and its heartbeat.

Every client writes its files under its own player's slot (slop-trace-p0-0001.txt, ...), in its
own user folder. A trace line is `<sequence> t<ticks> h<handles> <category> <text>`; the heartbeat is the
category `beat`, with `key=value` pairs and a `p<slot>(key=value ...)` part per player.
"""
import pathlib
import re

TRACE = 'slop-trace'
BEAT = 'slop-beat'
COMMAND_FILE = 'slop-cmd'
LINE = re.compile(r'(\d+) t(\d+) h(\d+) (\S+) ?(.*)')


def clear(folder):
    """Removes what earlier games left: trace chunks, command files, beat files."""
    folder = pathlib.Path(folder)
    for pattern in (TRACE + '-*.txt', COMMAND_FILE + '-*.txt', BEAT + '*.txt'):
        for stale in folder.glob(pattern):
            stale.unlink(missing_ok=True)


def _folders(folders):
    return [pathlib.Path(folders)] if isinstance(folders, (str, pathlib.Path)) else [pathlib.Path(f) for f in folders]


def chunks(folders, slot):
    """The trace files of the client playing that slot, in order, from whichever folder has them."""
    return sorted((c for f in _folders(folders) for c in f.glob(f'{TRACE}-p{slot}-*.txt')), key=lambda c: c.name)


def read(folders, slot):
    """Every line the client playing that slot has written, oldest first."""
    lines = []
    for chunk in chunks(folders, slot):
        lines += re.findall(r'Preload\( "(.*)" \)', chunk.read_text(errors='replace'))
    lines.sort(key=lambda line: int(line.split(' ', 1)[0]) if line.split(' ', 1)[0].isdigit() else 0)
    return lines


def without_handles(line):
    """A line with its handle ids taken out, for comparing clients: handles made by local-only
    code differ between clients that are perfectly in step."""
    return re.sub(r'handles=\d+ ?', '', re.sub(r'^(\d+ t\d+) h\d+', r'\1', line))


def of_kind(lines, kind):
    return [line for line in lines if (match := LINE.match(line)) and match.group(4) == kind]


class Beat(dict):
    """One heartbeat: tick, handles and the map's own keys; players by slot."""

    @property
    def players(self):
        return self['players']

    def player(self, slot, key, default=None):
        return self.players.get(slot, {}).get(key, default)

    def gold(self, slot):
        return self.player(slot, 'g')

    def lumber(self, slot):
        return self.player(slot, 'l')


def _value(text):
    if re.fullmatch(r'-?\d+', text):
        return int(text)
    if text in ('true', 'false'):
        return text == 'true'
    return text


def parse_beat(line):
    match = LINE.match(line)
    if not match or match.group(4) != 'beat':
        return None
    body = match.group(5)
    beat = Beat(players={}, line=int(match.group(1)), tick=int(match.group(2)))
    for slot, fields in re.findall(r'p(\d+)\(([^)]*)\)', body):
        beat['players'][int(slot)] = {k: _value(v) for k, v in re.findall(r'(\w+)=(\S+)', fields)}
    for key, value in re.findall(r'(?:^|\s)(\w+)=([^\s(]+)(?=\s|$)', re.sub(r'p\d+\([^)]*\)', '', body)):
        beat[key] = _value(value)
    return beat


def last_beat(lines):
    for line in reversed(lines):
        beat = parse_beat(line)
        if beat:
            return beat
    return None


UNIT = re.compile(r'p(\d+) id=(\d+) type=(\S+) at=(-?\d+),(-?\d+) life=(-?\d+) order=(\S*)')


def parse_unit(line):
    match = UNIT.search(line)
    if not match:
        return None
    return dict(player=int(match.group(1)), id=int(match.group(2)), type=match.group(3), x=int(match.group(4)),
                y=int(match.group(5)), life=int(match.group(6)), order=match.group(7))


def polling_folder(folders, slot):
    """The folder where the client playing that slot polls for commands, if any."""
    return next((f for f in _folders(folders) if (f / f'{BEAT}-p{slot}.txt').exists()), None)


def polling(folder, slot):
    """The command file the client playing that slot polls next (its heartbeat's cmdpoll), or 0 when
    its heartbeat file has none yet: the library makes the file before it first writes one."""
    beat = pathlib.Path(folder) / f'{BEAT}-p{slot}.txt'
    if not beat.exists():
        return 0
    return max((int(found.group(1)) for found in re.finditer(r'cmdpoll=(\d+)', beat.read_text(errors='replace'))),
               default=0)


CREATED = re.compile(r'p(\d+) id=(\d+) type=(\S+) at=(-?\d+),(-?\d+)(?: tag=(\S+))?')


def parse_created(line):
    match = CREATED.search(line)
    return match and dict(player=int(match.group(1)), id=int(match.group(2)), type=match.group(3),
                          x=int(match.group(4)), y=int(match.group(5)), tag=match.group(6))


def parse_fields(line):
    """The key=value pairs of an 'inspect' or 'hit' line, numbers as numbers."""
    fields = dict(re.findall(r'(\w+)=(\S+)', line))
    out = {}
    for key, value in fields.items():
        if re.fullmatch(r'-?\d+', value):
            out[key] = int(value)
        elif re.fullmatch(r'-?\d+\.\d+', value):
            out[key] = float(value)
        else:
            out[key] = value
    if 'dmg' in out:
        base, dice = str(out['dmg']).split('+')
        number, sides = dice.split('d')
        out['damage_min'] = int(base) + int(number)
        out['damage_max'] = int(base) + int(number) * int(sides)
    if 'at' in out and ',' in str(out['at']):
        x, y = str(out['at']).split(',')
        out['x'], out['y'] = int(x), int(y)
    if 'life' in out and '/' in str(out['life']):
        life, most = str(out['life']).split('/')
        out['life'], out['max_life'] = int(life), int(most)
    return out


def write_command(folder, slot, line, command_id, ahead=4, first=0):
    """Drops a command for the file channel of the client playing that slot: a preload file that
    sets the carrier tooltip, in the few names just ahead of the one that client is polling (a
    name polled while missing is never read again). The client runs it as its own player.
    `ahead` is how many polls (the library's POLL_SECONDS each) past the announced one the names start.
    `first` is the lowest name to use: past the previous command's first name, so a command
    written before the client has read the last one queues behind it instead of overwriting it
    (the client reads one name a poll, in order). Returns the names written, or None when no
    game is polling."""
    folder = pathlib.Path(folder)
    polled = polling(folder, slot)
    if polled == 0:
        return None
    spread = 8
    payload = f'CMD:{command_id}:{line}'.replace('"', "'").encode()
    body = (b'function PreloadFiles takes nothing returns nothing\n\r\n'
            b'\tcall PreloadStart()\r\n'
            b'\tcall Preload( "")\ncall BlzSetAbilityTooltip(\'ANcl\', "' + payload + b'", 0)\n//" )\r\n'
            b'\tcall PreloadEnd( 0.0 )\r\n\nendfunction\n\n\r\n')
    start = max(polled + ahead, first)
    names = range(start, start + spread)
    for number in names:
        (folder / f'{COMMAND_FILE}-p{slot}-{number:04d}.txt').write_bytes(body)
    for old in folder.glob(f'{COMMAND_FILE}-p{slot}-*.txt'):
        if int(old.stem.rsplit('-', 1)[-1]) < polled:
            old.unlink(missing_ok=True)
    return list(names)
