"""Persisted native expedition lifecycle and the friends-server region rules."""
from contextlib import closing
import hashlib
import json
import secrets
import sqlite3
import struct
import time

from els_server.domain.pet_expedition import REGION_REWARDS, board_missions
from els_server.protocol import pet_expedition_messages as wire
from els_server.protocol.protocol_codec import encode_event
from els_server.storage.companion_state import rows
from els_server.storage.inventory_state import InventoryFull, grant_items, load_items
from els_server.storage.life_stamina import day, snapshot as life_snapshot
from els_server.storage.read_scope import snapshot_connection
from els_server.storage.sqlite_timing import _busy, write_transaction


def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS pet_expedition_runs(
        owner INTEGER PRIMARY KEY REFERENCES characters(uid),mission INTEGER NOT NULL CHECK(mission BETWEEN 1 AND 4),
        pets TEXT NOT NULL,started_at INTEGER NOT NULL,ends_at INTEGER NOT NULL,
        refresh_day INTEGER NOT NULL,generation INTEGER NOT NULL,rate INTEGER NOT NULL CHECK(rate BETWEEN 0 AND 200))''')
    db.execute('''CREATE TABLE IF NOT EXISTS pet_expedition_receipts(
        operation TEXT PRIMARY KEY,owner INTEGER NOT NULL,account INTEGER NOT NULL,action TEXT NOT NULL,
        digest TEXT NOT NULL,result_json TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS pet_expedition_pending_rewards(
        owner INTEGER PRIMARY KEY REFERENCES pet_expedition_runs(owner) ON DELETE CASCADE,
        generation INTEGER NOT NULL,rewards_json TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS pet_expedition_regional_boards(
        owner INTEGER PRIMARY KEY REFERENCES pet_expedition_runs(owner) ON DELETE CASCADE,
        missions TEXT NOT NULL, active_region INTEGER NOT NULL CHECK(active_region BETWEEN 0 AND 9))''')


def authority(db, owner, account, guard):
    from els_server.storage.item_actor import require_active_character
    from els_server.storage.profession_state import require_owner
    if not db.in_transaction or not callable(guard):raise ValueError('Expedition actual actor writer required')
    guard(db);require_active_character(db,owner);require_owner(db,owner,account)
    if db.execute('SELECT level FROM characters WHERE uid=?',(owner,)).fetchone()!=(99,):
        raise ValueError('Original expedition level99')


def _draw(randbelow, bound):
    value=randbelow(bound)
    if type(value) is not int or not 0<=value<bound:raise ValueError('Expedition random range')
    return value


def _saved_board(db, owner):
    return db.execute('SELECT mission,pets,started_at,ends_at,refresh_day,generation,rate '
                      'FROM pet_expedition_runs WHERE owner=?', (owner,)).fetchone()


def _rotate(choices, randbelow):
    return choices[_draw(randbelow, len(choices))]


def _regional_board(db, owner, current):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='pet_expedition_regional_boards'").fetchone():
        stored = db.execute('SELECT missions,active_region FROM pet_expedition_regional_boards WHERE owner=?',
                            (owner,)).fetchone()
        if stored is not None:
            return {1: current[0], **{int(region): mission for region, mission in json.loads(stored[0]).items()}}, stored[1]
    # Runs saved before the regional release can only be active in Moqi.
    return {1: current[0]}, 1 if json.loads(current[1]) else 0


def _save_regions(db, owner, missions, active_region):
    regional = {region: mission for region, mission in missions.items() if region != 1}
    db.execute('''INSERT INTO pet_expedition_regional_boards VALUES(?,?,?)
                  ON CONFLICT(owner) DO UPDATE SET missions=excluded.missions,active_region=excluded.active_region''',
               (owner, json.dumps(regional), active_region))


def _save_run(db, owner, current):
    db.execute('UPDATE pet_expedition_runs SET mission=?,pets=?,started_at=?,ends_at=?,refresh_day=?,generation=?,rate=? WHERE owner=?',
               (*current, owner))


def board(db, owner, now, randbelow):
    choices = board_missions()
    today = day(now)
    current = _saved_board(db, owner)
    if current is None:
        current = (_rotate(choices[1], randbelow), '[]', 0, 0, today, 1, 0)
        db.execute('INSERT INTO pet_expedition_runs VALUES(?,?,?,?,?,?,?,?)', (owner, *current))
        missions, active_region = {1: current[0]}, 0
    else:
        missions, active_region = _regional_board(db, owner, current)
    if current[4] < today and not active_region:
        missions = {region: _rotate(options, randbelow) for region, options in choices.items()}
        current = (missions[1], '[]', 0, 0, today, current[5] + 1, 0)
        _save_run(db, owner, current)
        _save_regions(db, owner, missions, 0)
    elif len(missions) == 1:
        missions.update((region, _rotate(options, randbelow)) for region, options in choices.items() if region != 1)
        _save_regions(db, owner, missions, active_region)
    return current, missions, active_region


def projection(db, owner, current, missions, active_region, region):
    if region != active_region:
        return dict(mission=missions[region], region=region, pets=[], started_at=0, ends_at=0)
    selected = json.loads(current[1])
    owned = {p['uid']: p for p in rows(db, owner, 'pet')}
    if len(set(selected)) != len(selected) or any(pet not in owned for pet in selected):
        raise ValueError('Expedition saved owned pets changed')
    return dict(mission=missions[region], region=region, pets=[owned[pet] for pet in selected],
                started_at=current[2], ends_at=current[3])


def _board_event(db, owner, current, missions, active_region):
    return wire.board_notice({region: projection(db, owner, current, missions, active_region, region)
                              for region in missions})


def _board_notice(db, owner, account, guard, current, missions, active_region):
    event = _board_event(db, owner, current, missions, active_region)
    encode_event(event)
    authority(db, owner, account, guard)
    return [event]


def initialize(path, owner, account, guard, *, now=None, randbelow=secrets.randbelow, timeout=10):
    # A complete board with an active run or today's offers needs no writer.
    with snapshot_connection(path, timeout=timeout) as db:
        db.execute('BEGIN')
        authority(db, owner, account, guard)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='pet_expedition_runs'").fetchone():
            current = _saved_board(db, owner)
            if current is not None:
                missions, active_region = _regional_board(db, owner, current)
                read_at = int(time.time()) if now is None else now
                if len(missions) == len(REGION_REWARDS) and (active_region or current[4] >= day(read_at)):
                    return _board_notice(db, owner, account, guard, current, missions, active_region)
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            authority(db, owner, account, guard)
            now = int(time.time()) if now is None else now
            ensure(db)
            return _board_notice(db, owner, account, guard, *board(db, owner, now, randbelow))


def require_available(db, owner, pet):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pet_expedition_runs'").fetchone():return
    row=db.execute('SELECT pets FROM pet_expedition_runs WHERE owner=?',(owner,)).fetchone()
    if row and pet in json.loads(row[0]):raise ValueError('Pet is exploring; cancel or complete expedition first')


def _discount(base, rate):
    # Current22B1E61..22B1E93 and22B1EFD..22B1F29 round a binary32 rate
    # to per-thousand units, then use signed integer division by1000.
    def f32(v):return struct.unpack('<f',struct.pack('<f',v))[0]
    units=int(f32(f32(f32(rate)*1000.0)+0.5))
    value=base*(1000-units)
    if value<0:raise ValueError('Original expedition discount exceeds cost')
    return value//1000


def _claim_rewards(db, owner, generation, region, rate, randbelow):
    from els_server.domain.inventory_items import TEMPLATE_BAG_GROUPS, VERIFIED_TEMPLATES

    pending = db.execute('SELECT rewards_json FROM pet_expedition_pending_rewards WHERE owner=? AND generation=?',
                         (owner, generation)).fetchone()
    if pending is None:
        rewards = {}
        primary, secondary, main_count = REGION_REWARDS[region]
        if rate >= 100 or _draw(randbelow, 100) < rate:
            rewards[primary] = main_count
        if rate > 100 and _draw(randbelow, 100) < rate - 100:
            rewards[secondary] = 1
        if not rewards:
            return rewards, []
    else:
        rewards = {int(template): quantity for template, quantity in json.loads(pending[0]).items()}

    plan = [dict(template=template, metadata=VERIFIED_TEMPLATES[template], group=TEMPLATE_BAG_GROUPS[template],
                 quantity=quantity) for template, quantity in rewards.items()]
    db.execute('SAVEPOINT expedition_reward_inventory')
    try:
        changes = grant_items(db, plan, owner)
    except InventoryFull:
        db.execute('ROLLBACK TO SAVEPOINT expedition_reward_inventory')
        if pending is None:
            db.execute('''INSERT INTO pet_expedition_pending_rewards(owner,generation,rewards_json) VALUES(?,?,?)
                          ON CONFLICT(owner) DO UPDATE SET generation=excluded.generation,
                          rewards_json=excluded.rewards_json''', (owner, generation, json.dumps(rewards)))
        return rewards, None
    finally:
        db.execute('RELEASE SAVEPOINT expedition_reward_inventory')
    return rewards, changes


def _confirmation_retry(db, owner, account, operation, action, digest):
    # A fresh confirmation uses a new transport sequence on the same selection.
    marker = f':pet-expedition:{owner}:'
    connection, _, sequence = operation.rpartition(marker)
    if not connection or not sequence.isdecimal():
        return None
    latest = db.execute('SELECT operation,owner,account,action,digest,result_json FROM pet_expedition_receipts '
                        'WHERE owner=? AND account=? ORDER BY rowid DESC LIMIT 1', (owner, account)).fetchone()
    if latest is None or latest[3:5] != (action, digest):
        return None
    previous_connection, _, previous_sequence = latest[0].rpartition(marker)
    if previous_connection != connection or not previous_sequence.isdecimal() or int(previous_sequence) >= int(sequence):
        return None
    return latest


def _exact_receipt(db, operation):
    return db.execute('SELECT operation,owner,account,action,digest,result_json FROM pet_expedition_receipts '
                      'WHERE operation=?', (operation,)).fetchone()


def _retry_for_board(db, owner, account, operation, action, digest, region, mission, selected, current, missions, active_region):
    if action == 'start':
        matches = active_region == region and missions.get(region) == mission and tuple(json.loads(current[1])) == selected
    else:
        matches = not active_region
    if matches:
        return _confirmation_retry(db, owner, account, operation, action, digest)
    return None


def _result_events(db, owner, account, guard, action, region, current, missions, active_region,
                   rewards, changes, quest_events=(), refreshed=False):
    state = projection(db, owner, current, missions, active_region, region)
    if action == 'complete':
        events = [wire.completion_ack(result=0, state=state, rewards=rewards, changes=changes)]
    else:
        ed = db.execute('SELECT ed FROM reward_balances WHERE uid=?', (owner,)).fetchone()[0]
        # Current24933B0/2493870 read but never use the auxiliaryi32.
        events = [wire.state_ack(0x8c2 if action == 'start' else 0x8c6,
                                 result=0, native_auxiliary=0, ed=ed, state=state)]
    from els_server.protocol.fishing_messages import life_notice
    events.append(life_notice(life_snapshot(db, owner, account)['current'], show_delta=False))
    events.extend(quest_events)
    if refreshed:
        events.append(_board_event(db, owner, current, missions, active_region))
    for event in events:
        encode_event(event)
    authority(db, owner, account, guard)
    return events


def _receipt_events(db, owner, account, guard, action, digest, region, current, missions, active_region, old):
    operation, saved_owner, saved_account, saved_action, saved_digest, saved_result = old
    if (saved_owner, saved_account, saved_action, saved_digest) != (owner, account, action, digest):
        raise ValueError('Conflicting expedition replay')
    result = json.loads(saved_result)
    rewards = {int(template): quantity for template, quantity in result['rewards'].items()}
    changes = []
    if result['positions']:
        # Reproject original changed positions from current owned inventory.
        inventory = {(item['group'], item['slot']): item for item in load_items(db, owner)}
        changes = [inventory[position] for position in map(tuple, result['positions']) if position in inventory]
    quest_events = []
    if action == 'complete':
        from els_server.storage.account_fishing_tasks_scope import replay_expedition
        quest_events = replay_expedition(db, owner, account, operation)
    return _result_events(db, owner, account, guard, action, region, current, missions, active_region,
                          rewards, changes, quest_events)


def _recover_committed(path, owner, account, guard, operation, action, digest, region, mission, selected):
    # A held writer cannot undo a committed receipt. Fresh requests still need the writer.
    with snapshot_connection(path, timeout=0) as db:
        db.execute('BEGIN')
        authority(db, owner, account, guard)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pet_expedition_runs'").fetchone():
            return None
        current = _saved_board(db, owner)
        if current is None:
            return None
        missions, active_region = _regional_board(db, owner, current)
        old = _exact_receipt(db, operation)
        if old is None:
            old = _retry_for_board(db, owner, account, operation, action, digest, region, mission, selected,
                                   current, missions, active_region)
        if old is not None:
            return _receipt_events(db, owner, account, guard, action, digest, region, current, missions, active_region, old)
        return None


def perform(path,owner,account,kind,payload,operation,guard,*,now=None,randbelow=secrets.randbelow):
    if not isinstance(operation,str) or not 1<=len(operation)<=200:
        raise ValueError('Expedition clock/operation')
    region,mission,selected=wire.request(kind,payload)
    if mission not in board_missions().get(region, ()):
        raise ValueError('Expedition mission does not belong to the selected region')
    action={0x8c1:'start',0x8c3:'complete',0x8c5:'cancel'}[kind]
    digest=hashlib.sha256(struct.pack('>QI',owner,kind)+payload).hexdigest()
    if now is not None and (type(now) is not int or now <= 0):
        raise ValueError('Expedition clock/operation')
    try:
        return _write_operation(path, owner, account, guard, operation, action, digest, region, mission, selected, now, randbelow)
    except sqlite3.OperationalError as error:
        if not _busy(error):
            raise
        recovered = _recover_committed(path, owner, account, guard, operation, action, digest, region, mission, selected)
        if recovered is None:
            raise
        return recovered


def _write_operation(path, owner, account, guard, operation, action, digest, region, mission, selected, now, randbelow):
    # Dispatch, cancel and claim all use the original five-second waiter.
    from els_server.domain.service_updates import writer_wait
    with closing(sqlite3.connect(path,timeout=writer_wait('pet_expedition'))) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            authority(db,owner,account,guard)
            now=int(time.time()) if now is None else now
            if type(now) is not int or now<=0:raise ValueError('Expedition clock/operation')
            ensure(db)
            old = _exact_receipt(db, operation)
            if old is not None:
                current = _saved_board(db, owner)
                if current is None:
                    raise ValueError('Expedition receipt missing current saved board')
                missions, active_region = _regional_board(db, owner, current)
                return _receipt_events(db, owner, account, guard, action, digest, region, current, missions, active_region, old)
            current, missions, active_region = board(db, owner, now, randbelow)
            old = _retry_for_board(db, owner, account, operation, action, digest, region, mission, selected,
                                   current, missions, active_region)
            if old is not None:
                return _receipt_events(db, owner, account, guard, action, digest, region, current, missions, active_region, old)
            if missions[region] != mission:
                if action != 'start' or active_region:
                    raise ValueError('Expedition mission was replaced')
                # An 8C0 replaces the entire native board. Refresh every region on a stale offer.
                state = projection(db, owner, current, missions, active_region, region)
                ed = db.execute('SELECT ed FROM reward_balances WHERE uid=?', (owner,)).fetchone()[0]
                events = [wire.state_ack(0x8c2, result=2005, native_auxiliary=0, ed=ed, state={**state, 'mission': mission}),
                          _board_event(db, owner, current, missions, active_region)]
                for event in events:
                    encode_event(event)
                authority(db, owner, account, guard)
                return events
            rewards, changes, quest_events = {}, [], []
            refreshed = False
            if action == 'start':
                if active_region:
                    raise ValueError('One expedition per character')
                from els_server.domain.pet_expedition import source_terms
                saved={p['uid']:p for p in rows(db,owner,'pet')}
                if any(p not in saved for p in selected):raise ValueError('Owned expedition pets required')
                active_pet=(db.execute('SELECT pet FROM companion_active WHERE owner=?',(owner,)).fetchone()or(0,))[0]
                from els_server.storage.housing_pets import require_available as housing_available
                for pet in selected:housing_available(db,owner,pet)
                facts=source_terms(mission,[saved[p]for p in selected],active_pet=active_pet)
                rate = facts['native_display_percent']
                if rate == 0:
                    raise ValueError('Expedition requires a positive original success rate')
                ed=_discount(facts['dispatch_ed'],facts['ed_reduce_rate'])
                minutes=_discount(facts['original_minutes'],facts['time_reduce_rate'])
                life_cost=_discount(facts['original_life'],facts['life_reduce_rate'])
                life=life_snapshot(db,owner,account)
                if life['current']<life_cost:raise ValueError('Insufficient saved expedition life')
                if db.execute('UPDATE reward_balances SET ed=ed-?,revision=revision+1 WHERE uid=? AND ed>=?',(ed,owner,ed)).rowcount!=1:
                    raise ValueError('Insufficient expedition ED')
                from els_server.storage.life_stamina import debit
                debit(db, owner, account, life_cost, expedition_base_cost=facts['original_life'])
                active_region = region
                current = (missions[1], json.dumps(selected), now, now + minutes * 60, current[4], current[5] + 1, rate)
            else:
                if active_region != region:
                    raise ValueError('No expedition in the requested region')
                if action=='complete':
                    if now<current[3]:raise ValueError('Expedition original deadline has not elapsed')
                    rewards,changes=_claim_rewards(db, owner, current[5], region, current[6], randbelow)
                    if changes is None:
                        empty=dict(mission=mission,region=region,pets=[],started_at=0,ends_at=0)
                        event=wire.completion_ack(result=682,state=empty,rewards={},changes=[])
                        encode_event(event)
                        authority(db,owner,account,guard)
                        return [event]
                elif now >= current[3]:
                    raise ValueError('Expedition has finished; collect the result')
                today = day(now)
                choices = board_missions()
                refreshed = current[4] < today
                if refreshed:
                    missions = {key: _rotate(options, randbelow) for key, options in choices.items()}
                elif action == 'complete':
                    missions[region] = _rotate(choices[region], randbelow)
                current = (missions[1], '[]', 0, 0, today, current[5] + 1, 0)
                active_region = 0
                db.execute('DELETE FROM pet_expedition_pending_rewards WHERE owner=?', (owner,))
            _save_run(db, owner, current)
            _save_regions(db, owner, missions, active_region)
            result=dict(rewards=rewards,positions=[[i['group'],i['slot']]for i in changes])
            db.execute('INSERT INTO pet_expedition_receipts VALUES(?,?,?,?,?,?)',(operation,owner,account,action,digest,json.dumps(result,sort_keys=True)))
            if action=='complete':
                from els_server.storage.account_fishing_tasks_scope import record_expedition
                quest_events=record_expedition(db,owner,account,operation,guard)
            return _result_events(db, owner, account, guard, action, region, current, missions, active_region,
                                  rewards, changes, quest_events, refreshed=refreshed)
