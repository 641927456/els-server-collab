"""Transactional UI stack splits/discards with operation receipts.

Receipt retries serialize CURRENT affected slots. They never repeat a decrement,
allocate a second UID, or clear a replacement that moved into a historical slot.
"""
from els_server.performance import clock_stage
from els_server.storage.item_actor import require_active_character
import hashlib
import json
import sqlite3
from contextlib import closing
from els_server.domain.inventory_items import TEMPLATE_MAX_STACKS, validate_item
from els_server.domain.item_expiration import require_current
from els_server.protocol.inventory_action_messages import (
    split_request, split_ack, discard_request, discard_ack)
from els_server.storage.bag_capacity import allowances
from els_server.storage.character_schema import character_uid
from els_server.storage.inventory_state import load_items
from els_server.storage.item_instances import insert,relocate,reduce_count,remove
from els_server.storage.equipment_receipt_state import current_changes
from els_server.storage.attendance_archive_guards import has_unreviewed_trigger


def _identity(uid, kind, payload, operation):
    uid = character_uid(uid)
    if not isinstance(operation, str) or not 1 <= len(operation) <= 160:
        raise ValueError('Inventory action operation identity')
    digest = hashlib.sha256(str(uid).encode() + b':' + str(kind).encode() + b':' + payload).hexdigest()
    return uid, digest


def _previous(db, operation, digest):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inventory_action_receipts'").fetchone():
        return None
    old = db.execute('SELECT request_hash,positions_json FROM inventory_action_receipts WHERE operation_id=?', (operation,)).fetchone()
    if old is not None:
        if old[0] != digest:
            raise ValueError('Conflicting inventory action retry')
        return [tuple(p) for p in json.loads(old[1])]
    return None


def _items_at_slots(items, slots):
    return [item for item in items if (item['group'], item['slot']) in slots]


def _commit(db, operation, digest, uid, kind, positions, before, after, *, guide_kind=None, compact_receipt=False):
    from els_server.storage.spell_socket_pending import invalidate_moved
    invalidate_moved(db,uid,before,after)
    db.execute('''CREATE TABLE IF NOT EXISTS inventory_action_receipts (
        operation_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, owner INTEGER NOT NULL,
        kind INTEGER NOT NULL, positions_json TEXT NOT NULL, before_json TEXT NOT NULL,
        after_json TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS inventory_action_receipts_kind_owner ON inventory_action_receipts(kind,owner)')
    receipt_before, receipt_after = before, after
    if compact_receipt:
        slots = set(positions)
        before_other = [item for item in before if (item['group'], item['slot']) not in slots]
        after_other = [item for item in after if (item['group'], item['slot']) not in slots]
        if before_other == after_other:
            receipt_before = _items_at_slots(before, slots)
            receipt_after = _items_at_slots(after, slots)
    db.execute('INSERT INTO inventory_action_receipts VALUES (?,?,?,?,?,?,?)',
               (operation, digest, uid, kind, json.dumps(positions),
                json.dumps(receipt_before, sort_keys=True), json.dumps(receipt_after, sort_keys=True)))
    from els_server.storage.growth_guide import inventory_fact
    inventory_fact(db,uid,kind,before,after,guide_kind=guide_kind)
    from els_server.storage.achievement_history import record_inventory_progress
    record_inventory_progress(db,uid,operation,digest,kind,before,after)
    from els_server.storage.title_actions import inventory
    inventory(db,uid,kind,positions,before,after)


def _full_inventory_for_triggers(db):
    # A trigger can change other rows during an otherwise local action.
    return has_unreviewed_trigger(db)


def split_stack(path, uid, payload, operation):
    source, destination, quantity = split_request(payload)
    uid, digest = _identity(uid, 0x555, payload, operation)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            require_active_character(db,uid)
            old = _previous(db, operation, digest)
            full_inventory = _full_inventory_for_triggers(db)
            if old is not None:
                with clock_stage('inventory_stack_replay'):
                    items = load_items(db, uid) if full_inventory else None
                    return split_ack(current_changes(db, operation, uid, 0x555, old, items))
            with clock_stage('inventory_stack_read'):
                if full_inventory:
                    items = load_items(db, uid)
                else:
                    selected = tuple(row[0] for row in db.execute(
                        'SELECT uid FROM inventory_items WHERE owner=? AND bag_group=? AND slot IN (?,?)',
                        (uid, source[0], source[1], destination[1])))
                    items = load_items(db, uid, item_uids=selected) if selected else []
            by_position = {(i['group'], i['slot']): i for i in items}
            limit = allowances(db, uid)[source[0]]
            if source[1] >= limit or destination[1] >= limit:
                raise ValueError('Unowned split destination')
            item = by_position.get(source)
            if item is None or destination in by_position:
                raise ValueError('Split needs an owned source and an empty destination')
            require_current(item)
            from els_server.domain.item_locks import require_unlocked
            require_unlocked(item)
            maximum=TEMPLATE_MAX_STACKS.get(item['template'])
            if maximum is None or maximum <= 1 or quantity > item['count']:
                raise ValueError('Invalid stack split quantity')
            if quantity == item['count']:
                remaining = None
                moved = validate_item(relocate(item,dict(item,slot=destination[1])))
            else:
                next_uid = db.execute('SELECT next_uid FROM inventory_sequence WHERE id=1').fetchone()[0]
                if type(next_uid) is not int or not 1 <= next_uid < 2**63 - 1:
                    raise ValueError('Split UID sequence bound')
                remaining = validate_item(dict(item, count=item['count'] - quantity))
                moved = validate_item(dict(item, uid=next_uid, count=quantity, slot=destination[1]))
            response = split_ack([(source, remaining), (destination, moved)])
            if remaining is None:
                db.execute('UPDATE inventory_items SET slot=? WHERE uid=? AND owner=?', (destination[1], item['uid'], uid))
            else:
                db.execute('UPDATE inventory_items SET count=? WHERE uid=? AND owner=?', (remaining['count'], item['uid'], uid))
                insert(db, uid, moved)
                db.execute('UPDATE inventory_sequence SET next_uid=? WHERE id=1', (moved['uid'] + 1,))
            with clock_stage('inventory_stack_verify'):
                if full_inventory:
                    load_items(db, uid)
                else:
                    load_items(db, uid, item_uids=(item['uid'], moved['uid']) if remaining is not None else (moved['uid'],))
            _commit(db, operation, digest, uid, 0x555, [source, destination], [item, None], [remaining, moved])
            return response


def _whole_temporary_discard_position(db, operation, digest, uid, item_uid, group):
    from els_server.storage.erp_support_quest_scope import exists
    from els_server.storage.item_instances import uid_reserved

    session, separator, sequence = operation.rpartition(':')
    if not separator or not sequence.isascii() or not sequence.isdecimal() or not session.endswith(f':{uid}'):
        return None
    sequence = int(sequence)
    if not 1 <= sequence < 2**32:
        return None
    if not exists(db, 'inventory_action_receipts'):
        return None
    prefix = session + ':'
    row = db.execute('''SELECT positions_json FROM inventory_action_receipts
                        WHERE owner=? AND kind=? AND request_hash=? AND after_json='[null]'
                          AND json_extract(positions_json,'$[0][0]')=?
                          AND substr(operation_id,1,?)=?
                          AND CAST(substr(operation_id,?) AS INTEGER) < ? LIMIT 1''',
                     (uid, 0x109, digest, group, len(prefix), prefix, len(prefix) + 1, sequence)).fetchone()
    if row is not None and not uid_reserved(db, item_uid):
        return tuple(json.loads(row[0])[0])
    return None


def discard(path, uid, payload, operation, *, with_updates=False, recovery_group=None,
            temporary_only=False, recovery_temporary=False, recovery_receive_group=None, guard=None):
    from els_server.storage import temporary_inventory as temporary
    from els_server.storage.read_scope import snapshot_connection

    if type(with_updates) is not bool:raise ValueError('Discard response mode')
    item_uid, quantity = discard_request(payload)
    uid, digest = _identity(uid, 0x109, payload, operation)
    allow_temporary = recovery_group is None or recovery_temporary
    recovery_groups = (recovery_group, recovery_receive_group)

    def committed_temporary(db, position):
        current = dict(temporary.rows(db, uid)).get(position[1])
        response = discard_ack(current, position)
        if guard is not None:
            guard(db)
        if recovery_group is not None:
            return response, [], None
        return (response, []) if with_updates else response

    if allow_temporary:
        # A committed retry only needs the current contents of its saved slot.
        # A fresh discard still enters the writer and checks the receipt again.
        with snapshot_connection(path) as db:
            db.execute('BEGIN')
            old = _previous(db, operation, digest)
            position = old[0] if old is not None else _whole_temporary_discard_position(
                db, operation, digest, uid, item_uid, temporary.GROUP)
            if position is not None and position[0] == temporary.GROUP:
                require_active_character(db, uid)
                return committed_temporary(db, position)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            if guard is not None:
                guard(db)
            require_active_character(db,uid)
            old = _previous(db, operation, digest)
            if allow_temporary:
                if old is not None and old[0][0] == temporary.GROUP:
                    return committed_temporary(db, old[0])
                if old is None:
                    saved = temporary.rows(db, uid, item_uid=item_uid)
                    if saved:
                        (slot,item), = saved
                        position = (temporary.GROUP,slot)
                        remaining = temporary.discard(db,uid,slot,item,quantity)
                        response = discard_ack(remaining,position)
                        before = dict(item,group=temporary.GROUP,slot=slot)
                        after = dict(remaining,group=temporary.GROUP,slot=slot) if remaining else None
                        _commit(db,operation,digest,uid,0x109,[position],[before],[after])
                        if guard is not None:
                            guard(db)
                        if recovery_group is not None:
                            freed = (item['template'], True) if remaining is None else None
                            return response, [], freed
                        return (response,[]) if with_updates else response
                    position = _whole_temporary_discard_position(db, operation, digest, uid, item_uid,
                                                                 temporary.GROUP)
                    if position is not None:
                        return committed_temporary(db, position)
            if temporary_only:
                raise ValueError('Discard requires a temporary item in this scene')
            full_inventory = _full_inventory_for_triggers(db)
            if old is not None:
                if recovery_group is not None and old[0][0] not in recovery_groups:
                    raise ValueError('Discard receipt belongs to another bag')
                with clock_stage('inventory_stack_replay'):
                    items = load_items(db, uid) if full_inventory else None
                    changes = current_changes(db, operation, uid, 0x109, old, items)
                position=old[0];response=discard_ack(dict(changes).get(position),position)
                if guard is not None:
                    guard(db)
                if with_updates:
                    from els_server.storage.inventory_management import _updates
                    updates=_updates([(p,i) for p,i in changes if p not in old])
                    return (response,updates,None) if recovery_group is not None else (response,updates)
                return response
            with clock_stage('inventory_stack_read'):
                items = load_items(db, uid) if full_inventory else load_items(db, uid, item_uid=item_uid)
            item = next((i for i in items if i['uid'] == item_uid), None)
            if item is None or item['group'] not in (1, 2, 3, 4, 5, 6, 7, 21, 27):
                raise ValueError('Discard requires an owned bag item')
            if recovery_group is not None and item['group'] not in recovery_groups:
                raise ValueError('Discard recovery requires the blocked bag')
            from els_server.domain.cartridge_registration_rules import require_unbound
            require_unbound(db,item_uid)
            from els_server.domain.cartridge_selection_box import BOX
            if item['template']==BOX:
                raise ValueError('Cartridge box discard eligibility is not yet qualified')
            require_current(item)
            from els_server.domain.item_locks import require_unlocked
            require_unlocked(item)
            # 2278D70 authorizes a concrete owned UID/count in bag inventory.
            # Do not reuse 2C5EF30's batch-cleanup classification as a general
            # discard permission: it excludes ordinary valid potions/equipment.
            if quantity > item['count']:
                raise ValueError('Discard exceeds owned count')
            remaining = reduce_count(item,item['count']-quantity) if quantity < item['count'] else None
            position = (item['group'], item['slot'])
            response = discard_ack(remaining, position)
            if remaining is not None:
                db.execute('UPDATE inventory_items SET count=? WHERE uid=? AND owner=?', (remaining['count'], item_uid, uid))
            else:
                from els_server.storage.equipment_page_state import require_not_saved
                require_not_saved(db, uid, (item_uid,))
                remove(db,uid,item)
            with clock_stage('inventory_stack_verify'):
                if full_inventory:
                    load_items(db, uid)
                else:
                    load_items(db, uid, item_uids=(item_uid,))
            _commit(db, operation, digest, uid, 0x109, [position], [item], [remaining])
            if guard is not None:
                guard(db)
            if recovery_group is not None:
                # Space for Receive All does not free a settlement reward slot.
                freed = (item['template'], remaining is None) if item['group'] == recovery_group else None
                return response, [], freed
            return (response,[]) if with_updates else response

from els_server.storage.sqlite_timing import write_transaction
