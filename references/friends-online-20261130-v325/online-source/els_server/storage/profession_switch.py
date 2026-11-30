"""Store a profession switch and payment in the same character transaction."""

from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
import time

from els_server.domain.manufacture_requirements import inventory_candidates
from els_server.domain.profession_switch_rules import TICKETS, change_costs
from els_server.protocol.profession_messages import ProfessionState, state_wire
from els_server.protocol.profession_switch_messages import switch_request
from els_server.storage import anvil
from els_server.storage.equipment_receipt_state import current_slot_changes
from els_server.storage.inventory_actions import _identity
from els_server.storage.inventory_state import load_items
from els_server.storage.item_instances import reduce_count, remove
from els_server.storage.manufacture import _active_owner, _authorize, initial_profession
from els_server.storage.npc_trade import balances, charge
from els_server.storage.profession_state import replace
from els_server.storage.read_scope import snapshot_connection
from els_server.storage.sqlite_timing import write_transaction


ARCHIVE = 'profession_switch_archives'
RECEIPT = 'profession_switch_receipts'


def _exists(db, table):
    return db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone() is not None


def _pack(state):
    row = asdict(state)
    row['counters'] = sorted(state.counters.items())
    return json.dumps(row, separators=(',', ':'))


def _unpack(profession, data):
    row = json.loads(data)
    entries = row['counters']
    row['counters'] = dict(entries)
    state = ProfessionState(**row)
    if state.profession != profession or len(entries) != len(row['counters']) or not 1 <= state.level <= 10:
        raise ValueError('Stored inactive profession state')
    state_wire(state)
    return state


def _inactive(db, owner, account):
    if not _exists(db, ARCHIVE):
        return {}
    states = {}
    for profession, saved_account, data in db.execute(
            'SELECT profession,account_id,state_json FROM profession_switch_archives WHERE uid=?', (owner,)):
        if saved_account != account:
            raise ValueError('Inactive profession owner changed')
        states[profession] = _unpack(profession, data)
    return states


def archived_levels(db, account):
    """Highest attained archived level from the account's current characters."""
    if not _exists(db, ARCHIVE):
        return {}
    levels = {}
    for profession, data in db.execute(
            'SELECT a.profession,a.state_json FROM profession_switch_archives a '
            'JOIN character_owners o ON o.uid=a.uid AND o.account_id=a.account_id '
            'WHERE o.account_id=?', (account,)):
        level = _unpack(profession, data).level
        levels[profession] = max(levels.get(profession, 0), level)
    return levels


def remaining_ed_changes(db, owner, account):
    limit, _, _ = change_costs()
    if not _exists(db, RECEIPT):
        return limit
    count, = db.execute(
        'SELECT COALESCE(SUM(use_ed),0) FROM profession_switch_receipts WHERE uid=? AND account_id=?',
        (owner, account)).fetchone()
    if not 0 <= count <= limit:
        raise ValueError('Stored ED profession change count')
    return limit - count


def view(db, owner, account):
    saved = _active_owner(db, owner, account)
    level, = db.execute('SELECT level FROM characters WHERE uid=?', (owner,)).fetchone()
    state = ProfessionState(**saved['state'])
    if level < 40 or state.profession not in (1, 2, 3) or not 1 <= state.level <= 10:
        raise ValueError('Profession change requires an existing profession')
    states = _inactive(db, owner, account)
    states[state.profession] = state
    for profession in (1, 2, 3):
        if profession not in states:
            states[profession] = initial_profession(profession)
    return dict(state=state, revision=saved['revision'], states=states, purse=balances(db, owner),
                remaining=remaining_ed_changes(db, owner, account))


def _receipt(db, owner, account, operation, digest, retry_prefix):
    if not _exists(db, RECEIPT):
        return None
    row = db.execute('SELECT account_id,request_hash,slots_json FROM profession_switch_receipts '
                     'WHERE uid=? AND operation=?', (owner, operation)).fetchone()
    if row is not None:
        if row[:2] != (account, digest):
            raise ValueError('Conflicting profession change retry')
        return json.loads(row[2]), True
    if retry_prefix is None:
        return None
    # A resumed native confirmation has a fresh sequence. Only the latest
    # switch in this login can acknowledge the already active profession.
    row = db.execute('SELECT request_hash,slots_json FROM profession_switch_receipts '
                     'WHERE uid=? AND account_id=? AND operation>=? AND operation<? '
                     'ORDER BY rowid DESC LIMIT 1',
                     (owner, account, retry_prefix, retry_prefix + ':')).fetchone()
    return (json.loads(row[1]), False) if row is not None and row[0] == digest else None


def _write_receipt(db, owner, account, operation, digest, use_ed, changes):
    db.execute('''CREATE TABLE IF NOT EXISTS profession_switch_receipts(
      uid INTEGER NOT NULL REFERENCES characters(uid), operation TEXT NOT NULL, account_id INTEGER NOT NULL,
      request_hash TEXT NOT NULL, use_ed INTEGER NOT NULL CHECK(use_ed IN (0,1)), slots_json TEXT NOT NULL,
      PRIMARY KEY(uid,operation))''')
    db.execute('INSERT INTO profession_switch_receipts VALUES (?,?,?,?,?,?)',
               (owner, operation, account, digest, int(use_ed), json.dumps(changes, separators=(',', ':'))))


def _save_outgoing(db, owner, account, state):
    db.execute('''CREATE TABLE IF NOT EXISTS profession_switch_archives(
      uid INTEGER NOT NULL REFERENCES characters(uid), profession INTEGER NOT NULL CHECK(profession BETWEEN 1 AND 3),
      account_id INTEGER NOT NULL, state_json TEXT NOT NULL, PRIMARY KEY(uid,profession))''')
    db.execute('''INSERT INTO profession_switch_archives VALUES (?,?,?,?)
      ON CONFLICT(uid,profession) DO UPDATE SET state_json=excluded.state_json''',
      (owner, state.profession, account, _pack(state)))


def _spend_tickets(db, owner, quantity, now):
    items = load_items(db, owner, bag_groups=(4,), item_templates=TICKETS)
    candidates = inventory_candidates(items, now=now)
    chosen = {}
    for template in TICKETS:
        for uid, count in candidates.get(template, ()):
            take = min(count, quantity)
            chosen[uid] = take
            quantity -= take
            if quantity == 0:
                break
        if quantity == 0:
            break
    if quantity:
        raise ValueError('Not enough eligible profession change tickets')

    slots = []
    for item in items:
        uid = item['uid']
        take = chosen.get(uid)
        if take is None:
            continue
        if take == item['count']:
            remove(db, owner, item)
        else:
            reduced = reduce_count(item, item['count'] - take)
            if db.execute('UPDATE inventory_items SET count=? WHERE owner=? AND uid=? AND count=?',
                          (reduced['count'], owner, uid, item['count'])).rowcount != 1:
                raise ValueError('Profession change ticket count changed')
        slots.append((item['group'], item['slot'], uid))
    return slots


def _reset_anvil_cooldown(db, owner, account):
    saved = anvil.snapshot(db, owner, account)
    if not saved['ready_at']:
        return
    if saved['revision'] >= 2**63 - 1 or db.execute(
            'UPDATE profession_anvil_states SET ready_at=0,revision=revision+1 '
            'WHERE uid=? AND account_id=? AND revision=?',
            (owner, account, saved['revision'])).rowcount != 1:
        raise ValueError('Profession change anvil state changed')


def _current_changes(db, owner, slots):
    if not slots:
        return []
    return current_slot_changes(db, owner, [(group, slot) for group, slot, _ in slots],
                                {uid for _, _, uid in slots})


def execute(path, owner, account, payload, operation, *, authorize, prepare, scene_guard=None, retry_prefix=None):
    """Prepare new switches before commit and reconstruct committed replies from a snapshot."""
    target, use_ed = switch_request(payload)
    owner, digest = _identity(owner, 0x4f8, payload, operation)

    def validate(db):
        _authorize(authorize)
        if scene_guard is not None:
            scene_guard(db)

    def prepared_reply(db, current, state, ed, remaining, slots, *, replayed, now):
        # Refresh affected slots and any surviving ticket from this snapshot.
        result = dict(state=state, states=current['states'], ed=ed, remaining=remaining,
                      changes=_current_changes(db, owner, slots), replayed=replayed, now=now)
        _authorize(authorize)
        reply = prepare(db, result)
        validate(db)
        return reply

    with snapshot_connection(path, timeout=0) as db:
        db.execute('BEGIN')
        old = _receipt(db, owner, account, operation, digest, retry_prefix)
        if old is not None:
            slots, exact = old
            validate(db)
            current = view(db, owner, account)
            if exact or current['state'].profession == target:
                return prepared_reply(db, current, current['state'], current['purse']['ed'],
                                      current['remaining'], slots, replayed=True, now=int(time.time()))

    # The original 0x4F9 wait is five seconds. Leave time for its reply.
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=rw', uri=True, timeout=4)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            validate(db)
            now = int(time.time())
            current = view(db, owner, account)
            active = current['state'].profession
            old = _receipt(db, owner, account, operation, digest, retry_prefix if target == active else None)
            if old is None:
                outgoing = current['state']
                incoming = current['states'][target]
                if target == active:
                    raise ValueError('Profession already active')
                _, ed_fees, ticket_counts = change_costs()
                if use_ed:
                    if incoming.level not in ed_fees or not current['remaining']:
                        raise ValueError('Profession change ED option unavailable')
                    ed = charge(db, owner, current['purse'], ed_fees[incoming.level])
                    slots = []
                else:
                    ed = current['purse']['ed']
                    slots = _spend_tickets(db, owner, ticket_counts[incoming.level], now)
                _save_outgoing(db, owner, account, outgoing)
                replace(db, owner, account, current['revision'], incoming)
                _reset_anvil_cooldown(db, owner, account)
                _write_receipt(db, owner, account, operation, digest, use_ed, slots)
                state, remaining = incoming, current['remaining'] - use_ed
            else:
                ed, state, remaining = current['purse']['ed'], current['state'], current['remaining']
                slots, _ = old
            return prepared_reply(db, current, state, ed, remaining, slots, replayed=old is not None, now=now)
