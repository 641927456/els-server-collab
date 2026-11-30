"""Native104/105 wearing: owned positions, stable UIDs and connection receipts."""
from els_server.storage.item_actor import require_active_character
import hashlib,json,sqlite3,struct,uuid
from contextlib import closing
from els_server.domain.inventory_items import FASHION_EQUIP_SLOTS,TEMPLATE_BAG_GROUPS
from els_server.domain.normal_equipment import definitions as normal_definitions
from els_server.domain.ordinary_accessories import definitions as accessory_definitions
from els_server.domain.equipment_requirements import catalog as requirements
from els_server.domain.fashion_state import move_ack,move_changes
from els_server.domain.bag_capacity import wire_limit
from els_server.storage.character_schema import character_uid
from els_server.storage.inventory_state import load_items
from els_server.storage.bag_capacity import allowances
from els_server.storage.attendance_archive_guards import has_unreviewed_trigger
from els_server.performance import clock_stage

def request_positions(payload):
    if not isinstance(payload,bytes) or len(payload)!=11:raise ValueError('Wear request length')
    sg,ss,dg,ds,flag=struct.unpack('>BiBiB',payload);positions=((sg,ss),(dg,ds))
    slots=set(requirements()[1].values())|set(FASHION_EQUIP_SLOTS.values())|{s for r in accessory_definitions().values() for s in r['slots']}
    if flag or positions[0]==positions[1] or any(not (g in (1,2,7,27) and 0<=s<wire_limit(g) or g==9 and s in slots) for g,s in positions):raise ValueError('Wear request positions')
    if sg!=dg and sg!=9 and dg!=9:raise ValueError('Wear bag classification')
    return positions

def ordinary_positions(positions):
    return any(g in (1,2) or g==9 and slot not in FASHION_EQUIP_SLOTS.values() for g,slot in positions)


def require_wearable(item,character):
    if item.get('sealed',False):raise ValueError('Unseal equipment before wearing')
    t=item['template']
    if t in normal_definitions():
        from els_server.domain.equipment_instance import require_wearable as require_normal
        require_normal(item,character)
    elif t in accessory_definitions():
        from els_server.domain.ordinary_accessories import require_wearable as require_accessory
        require_accessory(item,character)
    elif t in FASHION_EQUIP_SLOTS:
        from els_server.game_data import client_data
        from els_server.domain.equipment_requirements import class_matches
        raw=client_data().item(t)['record']
        if raw[0xd2] and raw[0xd2]!=character['unit_type'] or not class_matches(character['unit_class'],raw[0xd3]):raise ValueError('Fashion character requirement')
        if raw[8]&4 and character['unit_type']!=10:raise ValueError('Companion fashion requirement')
    else:raise ValueError('Outside ordinary wearable scope')

def _affected_items(db,uid,positions,*,include_worn=False):
    where=' OR '.join('(bag_group=? AND slot=?)' for _ in positions)
    values=tuple(value for position in positions for value in position)
    if include_worn:where+=' OR bag_group=9'
    uids=tuple(row[0] for row in db.execute(
        'SELECT uid FROM inventory_items WHERE owner=? AND ('+where+')',(uid,*values)))
    return load_items(db,uid,item_uids=uids) if uids else []


def move(path,payload,uid,*,account_id,session_id,sequence,validate=lambda:None,prepare=None,guard=lambda db:None,owned_gm_items=lambda:()):
    uid=character_uid(uid);source,destination=request_positions(payload)
    if type(account_id) is not int or account_id<=0 or type(session_id) is not str:raise ValueError('Wear account/session')
    connection=uuid.UUID(session_id)
    if connection.version!=4 or str(connection)!=session_id or type(sequence) is not int or not 1<=sequence<2**32:raise ValueError('Wear operation identity')
    operation=session_id+':wear104:'+str(uid)+':'+str(sequence)
    digest=hashlib.sha256(struct.pack('>Q',uid)+payload).hexdigest()
    from els_server.storage.sqlite_timing import write_transaction
    with closing(sqlite3.connect(path,timeout=10)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            require_active_character(db,uid);validate();guard(db)
            if db.execute('SELECT account_id FROM character_owners WHERE uid=?',(uid,)).fetchone()!=(account_id,):raise ValueError('Wear owner mismatch')
            row=db.execute('SELECT unit_type,unit_class,level FROM characters WHERE uid=?',(uid,)).fetchone()
            if row is None:raise ValueError('Wear character missing')
            character=dict(unit_type=row[0],unit_class=row[1],level=row[2])
            from els_server.game_data import client_data
            if client_data().unit(character['unit_class'])['unitType']!=character['unit_type']:raise ValueError('Wear actor class identity')
            limits=allowances(db,uid)
            if any(g!=9 and s>=limits[g] for g,s in (source,destination)):raise ValueError('Wear unowned bag position')
            # Retain the full-state comparison for saves with SQL triggers.
            # The normal writer mutates only the expressly selected UIDs.
            whole_bag=has_unreviewed_trigger(db)
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wear_move_receipts'").fetchone()
            old=db.execute('SELECT owner,account_id,request_hash,positions_json FROM wear_move_receipts WHERE operation_id=?',(operation,)).fetchone() if exists else None
            if old is not None:
                changed_positions=[tuple(p) for p in json.loads(old[3])]
                if old[:3]!=(uid,account_id,digest) or changed_positions[:2]!=[source,destination]:raise ValueError('Wear receipt conflict')
                with clock_stage('wear_receipt_items'):
                    items=load_items(db,uid) if whole_bag else _affected_items(db,uid,changed_positions)
                    positions={(i['group'],i['slot']):i for i in items}
                response=move_ack([(p,positions.get(p)) for p in changed_positions]);validate();guard(db);return response
            with clock_stage('wear_move_items'):
                before=load_items(db,uid) if whole_bag else _affected_items(db,uid,(source,destination),include_worn=True)
                positions={(i['group'],i['slot']):i for i in before}
                if not whole_bag and source[0] in (7,27) and destination[0]==9:
                    # Cross-tab displacement needs occupied slots, not the
                    # unrelated costume instances behind those slots.
                    for row in db.execute('SELECT bag_group,slot FROM inventory_items WHERE owner=? AND bag_group IN (7,27)',(uid,)):
                        positions.setdefault(row,None)
            first,second=positions.get(source),positions.get(destination)
            if first is None:raise ValueError('Wear empty source')
            from els_server.domain.operational_updates import paused
            simple_unwear=source[0]==9 and destination[0] in (1,2) and second is None
            if not simple_unwear and ordinary_positions((source,destination)) and paused('ordinary_wear'):
                raise ValueError('Ordinary wear paused')
            from els_server.domain.item_expiration import require_current
            for item in (first,second):
                if item is None:continue
                require_current(item)
                t=item['template']
                if source[0]==destination[0]==1 and TEMPLATE_BAG_GROUPS.get(t)==1:
                    continue
                if t not in normal_definitions() and t not in accessory_definitions() and t not in FASHION_EQUIP_SLOTS:
                    from els_server.diagnostic_evidence import record_observation
                    record_observation('inventory_move','unsupported_item_category',
                        dict(template=t,source=source,destination=destination))
                    raise ValueError('Wear item scope')
            changes=move_changes(source,destination,first,second,positions,limits)
            changed_items=[item for pos,item in changes if item]
            gm_items=owned_gm_items()
            if gm_items:character['_owned_gm_equipment']=gm_items
            for item in changed_items:
                if item['group']==9:require_wearable(item,character)
            from els_server.domain.ring_wear import require_compatible
            projected={i['uid']:i for i in before};projected.update({i['uid']:i for i in changed_items})
            for item in changed_items:require_compatible(item,projected.values())
            from els_server.storage.item_expiration import activate
            changes=tuple((position,activate(db,uid,item)if item is not None and item['group']==9 else item)
                          for position,item in changes)
            changed_items=[item for position,item in changes if item is not None]
            positions_json=json.dumps([p for p,item in changes],separators=(',',':'))
            response=move_ack(changes)
            if prepare is not None:prepare(db,changes,character)
            validate()
            from els_server.storage.spell_socket_pending import invalidate_moved
            invalidate_moved(db,uid,[first,second],changed_items)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='equipment_engrave_previews'").fetchone():
                db.execute('DELETE FROM equipment_engrave_previews WHERE item_uid IN (SELECT uid FROM inventory_items WHERE owner=? AND uid IN (?,?))',(uid,first['uid'],second['uid'] if second else 0))
            for item in (first,second):
                if item and db.execute('UPDATE inventory_items SET slot=? WHERE uid=? AND owner=?',(-item['uid'],item['uid'],uid)).rowcount!=1:raise ValueError('Wear retained UID owner')
            for item in changed_items:
                if db.execute('UPDATE inventory_items SET bag_group=?,slot=? WHERE uid=? AND owner=?',(item['group'],item['slot'],item['uid'],uid)).rowcount!=1:raise ValueError('Wear position owner')
            with clock_stage('wear_move_verify'):
                expected={i['uid']:i for i in before}
                expected.update({i['uid']:i for i in changed_items})
                after=load_items(db,uid) if whole_bag else load_items(db,uid,item_uids=tuple(expected))
                if expected!={i['uid']:i for i in after}:raise ValueError('Wear changed item state')
            db.execute("CREATE TABLE IF NOT EXISTS wear_move_receipts (operation_id TEXT PRIMARY KEY,owner INTEGER NOT NULL REFERENCES characters(uid),account_id INTEGER NOT NULL,request_hash TEXT NOT NULL CHECK(length(request_hash)=64),positions_json TEXT NOT NULL)")
            db.execute('INSERT INTO wear_move_receipts VALUES (?,?,?,?,?)',(operation,uid,account_id,digest,positions_json));validate();guard(db)
            return response
