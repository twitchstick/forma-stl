"""Which spool is in which slot: following tagged spools, matching new ones, and asking the owner.

A Bambu Lab spool has a tag, so Forma can work out which one it is. Other spools are only
known by the material and color set on the printer, so when a slot changes Forma asks.
Everything it works out by itself is noted on the Filament page and can be undone.
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

STEADY = 3  # looks in a row before a changed slot is believed: a printer re-reads a spool in steps
SAME_COLOR = 90  # how far apart (0 to 441) two colours may be and still be one filament
TAG_COLOR = 40  # the same, for a tag, which holds the maker's own colour
CLEARLY_NEARER = 15  # the best match must beat another filament by this much
WEIGHT_SLACK = 5  # percent the printer and Forma may differ before the printer is believed
NOTE_DAYS = 7
QUESTIONS = ('which', 'same')  # the other kinds, 'matched' and 'added', are notes
HEX = re.compile(r'^#[0-9A-Fa-f]{6}$')


def distance(a, b):
    """How different two #RRGGBB colours are, from 0 to 441. An unknown colour is neither near nor far."""
    if not (HEX.match(a or '') and HEX.match(b or '')):
        return SAME_COLOR
    parts = ((int(a[n : n + 2], 16) - int(b[n : n + 2], 16)) ** 2 for n in (1, 3, 5))
    return sum(parts) ** 0.5


def contents(slot):
    """What tells one roll in a slot from another."""
    return slot['tag'] or f'{slot["material"]}|{slot["color"]}'


def fits(spool, mark):
    """Whether a spool could be what the printer reports, when there is no tag to say so."""
    material, _, color = mark.partition('|')
    alike = spool['material'].lower().startswith(material.lower())  # "PLA+" is set as PLA on the printer
    return bool(material and color) and alike and distance(spool['color'], color) < SAME_COLOR


def words(value):
    return set(re.findall(r'[\w+]+', value.lower()))


def best_match(spools, slot):
    """(the spools of the filament a tag describes, whether it is unclear which filament that is)."""
    said = words(slot['name'] or slot['material'])
    alike = [
        (distance(s['color'], slot['color']), s)
        for s in spools
        if 'bambu' in s['label'].lower() and said <= words(s['label'])
    ]
    near = sorted((d, s['label']) for d, s in alike if d <= TAG_COLOR)
    if not near:
        return [], False
    names = {label for d, label in near if d <= near[0][0] + CLEARLY_NEARER}
    return [s for d, s in alike if s['label'] == near[0][1] and d <= TAG_COLOR], len(names) > 1


class SlotKeeper:
    def __init__(self, filament):
        self.filament, self.db = filament, filament.db
        self.changed = {}  # (printer id, slot) -> how many looks in a row something else was there
        with self.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS slot_state(printer_id TEXT NOT NULL REFERENCES printers(id) ON DELETE CASCADE,slot TEXT NOT NULL,mark TEXT NOT NULL,emptied INTEGER NOT NULL DEFAULT 0,handled TEXT NOT NULL DEFAULT '',PRIMARY KEY(printer_id,slot));
            CREATE TABLE IF NOT EXISTS slot_notes(printer_id TEXT NOT NULL REFERENCES printers(id) ON DELETE CASCADE,slot TEXT NOT NULL,kind TEXT NOT NULL,spool_id TEXT REFERENCES spools(id) ON DELETE CASCADE,about TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(printer_id,slot));
            ''')

    # --- Questions and notes ---

    def note(self, c, printer_id, slot, kind, spool_id, stamp, **more):
        about = {k: slot[k] for k in ('label', 'material', 'name', 'color')}
        c.execute(
            'INSERT OR REPLACE INTO slot_notes(printer_id,slot,kind,spool_id,about,created_at) VALUES (?,?,?,?,?,?)',
            (printer_id, slot['slot'], kind, spool_id, json.dumps({**about, **more}), stamp),
        )

    def note_at(self, c, printer_id, slot):
        row = c.execute('SELECT * FROM slot_notes WHERE printer_id=? AND slot=?', (printer_id, slot)).fetchone()
        return {**dict(row), 'about': json.loads(row['about'])} if row else None

    def notes(self, c):
        """What the Filament page shows. Old notes go by themselves; questions wait for an answer."""
        since = (datetime.now(timezone.utc) - timedelta(days=NOTE_DAYS)).isoformat()
        return [
            {
                **{k: r[k] for k in ('printer_id', 'printer_name', 'slot', 'kind', 'spool_id', 'created_at')},
                **{k: v for k, v in json.loads(r['about']).items() if k != 'adjust'},
            }
            for r in c.execute(
                'SELECT n.*,p.name AS printer_name FROM slot_notes n JOIN printers p ON p.id=n.printer_id '
                "WHERE n.kind IN ('which','same') OR n.created_at>=? ORDER BY n.created_at DESC,n.slot",
                (since,),
            )
        ]

    def dismiss(self, c, printer_id, slot):
        c.execute('DELETE FROM slot_notes WHERE printer_id=? AND slot=?', (printer_id, slot))

    def undo(self, c, printer_id, slot, stamp):
        """Take back what Forma worked out for a slot and ask instead. False when there is nothing to undo."""
        note = self.note_at(c, printer_id, slot)
        if not note or note['kind'] in QUESTIONS:
            return False
        spool_id, about = note['spool_id'], {**note['about'], 'slot': slot}
        adjust = about.pop('adjust', None)
        self.place(c, spool_id, None, '', stamp)
        if note['kind'] == 'added':
            c.execute("DELETE FROM filament_usage WHERE spool_id=? AND source='adjust'", (spool_id,))
            c.execute('DELETE FROM spools WHERE id=?', (spool_id,))
            spool_id = None
        else:
            c.execute('DELETE FROM filament_usage WHERE id=?', (adjust,))
            c.execute("UPDATE spools SET tag='' WHERE id=?", (spool_id,))
        # Dated as before, so prints made since then follow the answer.
        self.note(c, printer_id, about, 'which', spool_id, note['created_at'])
        return True

    # --- Putting spools in slots ---

    def place(self, c, spool_id, printer_id, slot, stamp):
        """Put a spool in a slot, taking out the one that was there. An empty slot takes the spool off the printer."""
        c.execute('DELETE FROM slot_notes WHERE spool_id=? OR (printer_id=? AND slot=?)', (spool_id, printer_id, slot))
        if printer_id and slot:
            c.execute(
                "UPDATE spools SET printer_id=NULL,slot='',slot_mark='',updated_at=? WHERE printer_id=? AND slot=? AND id!=?",
                (stamp, printer_id, slot, spool_id),
            )
        else:
            printer_id, slot = None, ''
        c.execute(
            "UPDATE spools SET printer_id=?,slot=?,slot_mark='',updated_at=? WHERE id=?",
            (printer_id, slot, stamp, spool_id),
        )

    def answer(self, c, spool, printer_id, slot, stamp):
        """The owner says which spool is in a slot. Prints made since Forma asked come off it too.

        Returns the prints that changed.
        """
        note = self.note_at(c, printer_id, slot) if slot else None
        self.place(c, spool['id'], printer_id, slot, stamp)
        if not note or note['kind'] not in QUESTIONS:
            return []
        rows = c.execute(
            'SELECT u.id,u.job_id,u.grams FROM filament_usage u JOIN print_jobs j ON j.id=u.job_id '
            'WHERE j.printer_id=? AND u.slot=? AND j.started_at>=? AND (u.spool_id IS NULL OR u.spool_id=?)',
            (printer_id, slot, note['created_at'], note['spool_id']),
        ).fetchall()
        for r in rows:
            cost = None if spool['price'] is None else r['grams'] * spool['price'] / spool['net_grams']
            c.execute(
                'UPDATE filament_usage SET spool_id=?,cost=?,name=?,color=? WHERE id=?',
                (spool['id'], cost, spool['label'], spool['color'], r['id']),
            )
        jobs = sorted({r['job_id'] for r in rows})
        for id in jobs:
            open_rows = c.execute('SELECT 1 FROM filament_usage WHERE job_id=? AND spool_id IS NULL', (id,)).fetchone()
            if not open_rows:
                c.execute('UPDATE print_jobs SET weighed=1 WHERE id=?', (id,))
        return jobs

    # --- Watching the printers ---

    def steady(self, key, different):
        """True once something else has been seen often enough in a row to believe it."""
        if not different:
            self.changed.pop(key, None)
            return False
        self.changed[key] = self.changed.get(key, 0) + 1
        if self.changed[key] < STEADY:
            return False
        del self.changed[key]
        return True

    def watch(self, c, printer_id, slots, stamp):
        """Follow one printer's slots. Returns the slots to ask the owner about."""
        states = {r['slot']: dict(r) for r in c.execute('SELECT * FROM slot_state WHERE printer_id=?', (printer_id,))}
        asked = []
        for key, slot in slots.items():
            if self.look(c, printer_id, slot, states.get(key), stamp):
                asked.append(slot)
        return asked

    def save_state(self, c, printer_id, slot, mark, emptied, handled):
        c.execute(
            'INSERT OR REPLACE INTO slot_state(printer_id,slot,mark,emptied,handled) VALUES (?,?,?,?,?)',
            (printer_id, slot, mark, emptied, handled),
        )

    def look(self, c, printer_id, slot, state, stamp):
        """One look at one slot. True when the owner should be asked which spool is in it."""
        key, empty = slot['slot'], slot['empty']
        first = state is None
        state = state or {'mark': '', 'emptied': 0, 'handled': ''}
        mark = state['mark'] if empty else contents(slot)
        spool = self.in_slot(c, printer_id, key)
        if spool and not spool['slot_mark'] and not empty:
            self.adopt(c, spool, slot, mark)
            self.save_state(c, printer_id, key, mark, 0, mark)
            self.steady((printer_id, key), False)
            return False

        different = first or (mark, int(empty)) != (state['mark'], state['emptied'])
        changed = self.steady((printer_id, key), different)
        if different and not changed:
            return False
        if changed:
            self.save_state(c, printer_id, key, mark, int(empty), state['handled'])
        if empty:
            # Often the same spool goes back in, so it stays where it was.
            if changed:
                c.execute(
                    "DELETE FROM slot_notes WHERE printer_id=? AND slot=? AND kind IN ('which','same')",
                    (printer_id, key),
                )
            return False

        if slot['tag']:
            known = c.execute('SELECT id FROM spools WHERE tag=? AND finished_at IS NULL', (slot['tag'],)).fetchone()
            if known:
                if not spool or spool['id'] != known['id']:
                    self.place(c, known['id'], printer_id, key, stamp)
                return False
        if spool and mark != spool['slot_mark']:
            if slot['tag'] or not fits(spool, mark):
                self.place(c, spool['id'], None, '', stamp)
                spool = None
            else:
                # The owner chose the spool first and then set its color on the printer.
                c.execute('UPDATE spools SET slot_mark=? WHERE id=?', (mark, spool['id']))
                changed = changed and fits(spool, spool['slot_mark'])
        if spool:
            if changed and not first and not slot['tag'] and self.could_be_another(c, spool, mark):
                self.note(c, printer_id, slot, 'same', spool['id'], stamp)
                return True
            return False

        if not c.execute('SELECT 1 FROM spools WHERE finished_at IS NULL').fetchone():
            return False  # The owner does not keep spools here.
        if slot['tag']:
            if state['handled'] == mark:
                return False  # Undone, or already asked.
            self.save_state(c, printer_id, key, mark, 0, mark)
            return self.recognize(c, printer_id, slot, stamp)
        if not changed or first:
            return False  # Rolls that were there before Forma looked are listed under "Loaded now".
        self.note(c, printer_id, slot, 'which', None, stamp)
        return True

    def in_slot(self, c, printer_id, slot):
        return c.execute('SELECT * FROM spools WHERE printer_id=? AND slot=?', (printer_id, slot)).fetchone()

    def adopt(self, c, spool, slot, mark):
        """The owner just said this spool is here, so what the printer reports is this spool."""
        tag = slot['tag'] or spool['tag']
        if slot['tag']:
            c.execute("UPDATE spools SET tag='' WHERE tag=? AND id!=?", (tag, spool['id']))
        c.execute('UPDATE spools SET slot_mark=?,tag=? WHERE id=?', (mark, tag, spool['id']))

    def could_be_another(self, c, spool, mark):
        """Whether another spool on the shelf looks just like the one that was in the slot."""
        rows = c.execute(
            "SELECT material,color FROM spools WHERE id!=? AND finished_at IS NULL AND slot='' AND tag=''",
            (spool['id'],),
        )
        return any(fits(s, mark) for s in rows)

    def recognize(self, c, printer_id, slot, stamp):
        """A tag Forma has not seen: find its spool on the shelf, or add it. True when it has to ask."""
        spools = self.filament.spools(c)
        same, unclear = best_match(spools, slot)
        if unclear or any(s['tag'] == slot['tag'] for s in spools):
            self.note(c, printer_id, slot, 'which', None, stamp)
            return True
        percent = 100 if slot['remaining'] is None else slot['remaining']
        free = [s for s in same if not s['finished_at'] and not s['tag'] and not s['slot']]
        measured = None
        if free:
            # Of several alike, the one with the nearest weight. They are listed oldest first.
            spool = min(free, key=lambda s: abs(100 * s['left_grams'] / s['net_grams'] - percent))
            left = percent / 100 * spool['net_grams']
            more = {}
            if (
                slot['remaining'] is not None
                and abs(spool['left_grams'] - left) > spool['net_grams'] * WEIGHT_SLACK / 100
            ):
                measured, more['adjust'] = left, str(uuid.uuid4())
                c.execute(
                    "INSERT INTO filament_usage(id,spool_id,grams,source,created_at) VALUES (?,?,?,'adjust',?)",
                    (more['adjust'], spool['id'], spool['left_grams'] - left, stamp),
                )
            kind, id = 'matched', spool['id']
        else:
            kind, more = 'added', {}
            like = same[-1] if same else None
            net = slot['net_grams'] or (like['net_grams'] if like else 1000)
            fields = {k: like[k] for k in ('material', 'brand', 'name', 'color', 'price', 'low_grams')} if like else {
                'material': slot['material'],
                'brand': 'Bambu Lab',
                'name': slot['name'],
                'color': slot['color'],
            }  # fmt: skip
            measured = percent / 100 * net if percent < 100 else None
            id = self.filament.insert(c, {**fields, 'net_grams': net, 'start_grams': percent / 100 * net}, stamp)
        self.place(c, id, printer_id, slot['slot'], stamp)
        self.adopt(c, self.in_slot(c, printer_id, slot['slot']), slot, contents(slot))
        self.note(c, printer_id, slot, kind, id, stamp, measured=measured, **more)
        return False
