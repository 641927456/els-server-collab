"""Character/private and account/shared bank instances, with atomic transfers."""
from els_server.storage.item_actor import require_active_character
from els_server.storage.inventory_receipt_images import read_images
import json,sqlite3,struct,time
from contextlib import closing
from els_server.domain.inventory_items import TEMPLATE_MAX_STACKS,validate_item
from els_server.domain.item_expiration import require_current,expired
from els_server.protocol.bank_messages import transfer_request,private_transfer_request,transfer_ack,sort_ack
from els_server.protocol.protocol_codec import Event
from els_server.storage.inventory_state import load_items
from els_server.storage.inventory_actions import _identity,_previous,_commit,_full_inventory_for_triggers
from els_server.performance import clock_stage
from els_server.storage.bag_capacity import allowances
from els_server.storage.item_instances import remove,insert,next_uid,relocate,read_stored,bag_group
from els_server.storage.character_schema import character_uid
from els_server.domain.bank_rules import TIERS,expansion_cost,require_storable


def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS private_bank_items (
        uid INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES characters(uid),
        slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 47), item_json TEXT NOT NULL,
        UNIQUE(owner,slot))''')
    db.execute('''CREATE TABLE IF NOT EXISTS shared_bank_items (
        uid INTEGER PRIMARY KEY, account_id INTEGER NOT NULL CHECK(account_id>0),
        slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 47), item_json TEXT NOT NULL,
        UNIQUE(account_id,slot))''')


def account_for(db,owner):
    character_uid(owner)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='character_owners'").fetchone():
        row=db.execute('SELECT account_id FROM character_owners WHERE uid=?',(owner,)).fetchone()
        if row is None:raise ValueError('Unknown bank owner')
        return row[0]
    if owner==1001:return 1
    raise ValueError('Unknown bank account')


def container(db,owner,group):
    if group==8:
        account_for(db,owner)
        return 'private_bank_items','owner',owner
    if group==16:return 'shared_bank_items','account_id',account_for(db,owner)
    raise ValueError('Unknown bank container')


def expire(db,owner):
    due=[e for e in load(db,owner,include_expired=True)+load(db,owner,include_expired=True,group=16) if expired(e['item'])]
    for entry in due:
        table,key,identity=container(db,owner,entry['position'][0])
        db.execute(f'DELETE FROM {table} WHERE uid=? AND {key}=?',(entry['item']['uid'],identity))
    return due


def _expiry_due(db,owner,*,now):
    # The sweep needs the stored deadline and template, including legacy
    # event templates with implicit deadlines. The writer still loads and
    # validates both complete containers before removing any instance.
    from els_server.domain.cartridge_registration_rules import _unique_json
    from els_server.domain.item_expiration import validate as validate_expiration
    account=account_for(db,owner)
    tables={row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('private_bank_items','shared_bank_items')"
    )}
    for table,key,identity in (('private_bank_items','owner',owner),
                               ('shared_bank_items','account_id',account)):
        if table not in tables:
            continue
        for raw, in db.execute(f'SELECT item_json FROM {table} WHERE {key}=?',(identity,)):
            item=_unique_json(raw)
            if type(item) is not dict or type(item.get('template')) is not int:
                raise ValueError('Invalid stored bank template')
            if 'expires_at' in item:
                validate_expiration(item['expires_at'])
            if expired(item,now=now):
                return True
    return False


def remove_due(path,owner,*,timeout=10):
    # An idle bank read shares only the operation-local query-only reader.
    # End that snapshot before the original writer reloads both containers.
    from time import time
    with snapshot_connection(path) as db:
        db.execute('BEGIN')
        if not _expiry_due(db,owner,now=int(time())):
            return []
    with closing(sqlite3.connect(path,timeout=timeout)) as db,write_transaction(db):
        due=expire(db,owner)
        if not due:return []
        return [Event(0x201,kind=0x105,payload=transfer_ack([(e['position'],None) for e in due]))]


def capacity(db,owner,group=8):
    _,_,identity=container(db,owner,group)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='bank_capacities'").fetchone():return 8
    row=db.execute('SELECT capacity FROM bank_capacities WHERE bank_group=? AND identity=?',(group,identity)).fetchone()
    value=row[0] if row else 8
    if value not in TIERS:raise ValueError('Invalid persisted bank tier')
    return value


def load(db,owner,include_expired=False,group=8,*,slots=(),item_uids=()):
    owner=character_uid(owner)
    table,key,identity=container(db,owner,group)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'",(table,)).fetchone():return []
    query=f'SELECT uid,slot,item_json FROM {table} WHERE {key}=?'
    selection=[]
    if slots:selection.append('slot IN ('+','.join('?' for _ in slots)+')')
    if item_uids:selection.append('uid IN ('+','.join('?' for _ in item_uids)+')')
    if selection:query+=' AND ('+' OR '.join(selection)+')'
    rows=db.execute(query+' ORDER BY slot',(identity,*slots,*item_uids)).fetchall()
    if not rows:return []
    from els_server.domain.cartridge_registration_rules import _unique_json,non_authority,require_unbound_items
    require_unbound_items(db,(r[0]for r in rows))
    limit=capacity(db,owner,group)
    entries=[];bag_uids=None
    for uid,slot,raw in rows:
        stored=read_stored(non_authority(_unique_json(raw)))
        from els_server.storage.equipment_chip_reset_history import hydrate
        item=hydrate(db,validate_item(stored))
        if item['uid']!=uid or item['group']==9 or slot>=limit:raise ValueError('Bank persisted instance/slot mismatch')
        # Reuse one collision lookup for this loaded container, after the
        # first item's original validation. Never retain it across load calls.
        if bag_uids is None:
            bag_uids={r[0]for r in db.execute(
                'SELECT uid FROM inventory_items WHERE uid IN ('+','.join('?'for _ in rows)+')',
                tuple(r[0]for r in rows))}
        if uid in bag_uids:raise ValueError('Bank instance is also in a bag')
        if include_expired or not expired(item):entries.append(dict(position=(group,slot),item=item))
    return entries


def snapshot(path,owner):
    with snapshot_connection(path) as db:
        db.execute('BEGIN')
        return account_view(db,owner)


def account_view(db,owner):
    return dict(bank_capacities={g:capacity(db,owner,g) for g in (8,16)},
                bank_items=load(db,owner)+load(db,owner,group=16))


def put(db,owner,position,item):
    from els_server.domain.cartridge_registration_rules import non_authority,require_unbound
    non_authority(item);require_unbound(db,item['uid'])
    if position[0] in (8,16):
        from els_server.storage.equipment_chip_reset_history import hydrate,legacy
        item=legacy(hydrate(db,validate_item(item)))
        ensure(db)
        table,key,identity=container(db,owner,position[0])
        if db.execute('SELECT 1 FROM inventory_items WHERE uid=?',(item['uid'],)).fetchone():raise ValueError('Bank UID remains in inventory')
        other='shared_bank_items' if position[0]==8 else 'private_bank_items'
        if db.execute(f'SELECT 1 FROM {other} WHERE uid=?',(item['uid'],)).fetchone():raise ValueError('Bank UID remains in another container')
        db.execute(f'INSERT INTO {table} VALUES (?,?,?,?)',
            (item['uid'],identity,position[1],json.dumps(validate_item(item),sort_keys=True)))
    else:
        moved=dict(item,group=position[0],slot=position[1])
        moved=relocate(item,moved)
        insert(db,owner,moved)


def delete(db,owner,position,item):
    if position[0] in (8,16):
        table,key,identity=container(db,owner,position[0])
        if db.execute(f'DELETE FROM {table} WHERE uid=? AND {key}=?',(item['uid'],identity)).rowcount!=1:
            raise ValueError('Bank instance owner changed')
    else:remove(db,owner,item)


def _transfer_items(db,owner,points,*,affected=(),full=False):
    if full:
        return load_items(db,owner)+load(db,owner)+load(db,owner,group=16)
    uids=set(affected)
    for group,slot in points:
        if group not in (8,16):
            row=db.execute('SELECT uid FROM inventory_items WHERE owner=? AND bag_group=? AND slot=?',
                           (owner,group,slot)).fetchone()
            if row is not None:uids.add(row[0])
    entries=load_items(db,owner,item_uids=tuple(sorted(uids))) if uids else []
    for group in (8,16):
        slots=tuple(slot for g,slot in points if g==group)
        if slots or affected:entries.extend(load(db,owner,group=group,slots=slots,item_uids=affected))
    return entries


def _positions(entries):
    return {tuple(entry['position']) if 'position' in entry else (entry['group'],entry['slot']):
            entry.get('item',entry) for entry in entries}


def current_transfer_changes(db,operation,owner,points,kind=0x551,*,full=False):
    """Refresh only committed affected UIDs still owned by this character/account."""
    row=db.execute('SELECT owner,kind,before_json,after_json FROM inventory_action_receipts WHERE operation_id=?',(operation,)).fetchone()
    if row is None or row[:2]!=(owner,kind):raise ValueError('Bank receipt owner or kind mismatch')
    try:
        before, after = map(json.loads, read_images(*row[2:]))
        if not isinstance(before,list) or not isinstance(after,list):raise ValueError('Bank receipt arrays')
        affected=set()
        for entry in before+after:
            if not isinstance(entry,dict):raise ValueError('Bank receipt entry')
            # Bank wrappers retain their original bag group in item_json;
            # only the wrapper position identifies the historic bank slot.
            if 'position' in entry:
                point=tuple(entry['position']);item=entry['item']
            else:point=(entry['group'],entry['slot']);item=entry
            if point in points:
                uid=item['uid']
                if type(uid) is not int or not 0<uid<2**63:raise ValueError('Bank receipt UID')
                affected.add(uid)
    except (TypeError,KeyError,json.JSONDecodeError) as exc:
        raise ValueError('Bank receipt history format') from exc
    positions=_positions(_transfer_items(db,owner,points,affected=tuple(sorted(affected)),full=full))
    ordered=list(dict.fromkeys([*points,*[p for p,item in positions.items() if item['uid'] in affected]]))
    return [(p,positions.get(p)) for p in ordered]


def transfer(path,owner,payload,operation,*,kind=0x551):
    if kind==0x551:
        source,destination,quantity,context,template=transfer_request(payload)
    else:
        source,destination,quantity=private_transfer_request(payload,kind)
        context=0;template=None
    owner,digest=_identity(owner,kind,payload,operation)
    points=(source,destination)
    with clock_stage('bank_transfer_replay_probe'),snapshot_connection(path) as reader:
        reader.execute('BEGIN')
        old=_previous(reader,operation,digest)
        if old is not None:
            require_active_character(reader,owner)
            stamp=int(time.time())
            if not _full_inventory_for_triggers(reader) and not _expiry_due(reader,owner,now=stamp):
                wire=transfer_ack(current_transfer_changes(reader,operation,owner,old,kind),kind=kind)
                if int(time.time())==stamp:return wire
    with closing(sqlite3.connect(path,timeout=10)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with write_transaction(db):
            require_active_character(db,owner)
            old=_previous(db,operation,digest)
            full=_full_inventory_for_triggers(db)
            with clock_stage('bank_transfer_expiry'):
                if full or _expiry_due(db,owner,now=int(time.time())):expire(db,owner)
            if old is not None:
                return transfer_ack(current_transfer_changes(db,operation,owner,old,kind,full=full),kind=kind)
            with clock_stage('bank_transfer_read_before'):
                before=_transfer_items(db,owner,points,full=full)
                positions=_positions(before)
            limits=allowances(db,owner);limits.update({g:capacity(db,owner,g) for g in (8,16)})
            if any(g not in limits or s>=limits[g] for g,s in (source,destination)):
                raise ValueError('Unowned bank/bag position')
            first,second=positions.get(source),positions.get(destination)
            if first is None:raise ValueError('Bank transfer source is empty')
            # Position-only native requests resolve the exact item and full count
            # under this writer lock, after checking for a committed retry.
            if template is None:template=first['template']
            if quantity is None:quantity=first['count']
            if first['template']!=template or quantity>first['count']:
                raise ValueError('Bank transfer item/quantity mismatch')
            # Context never selects a SQL owner. Accept only zero or an identity
            # already owned by this connection, regardless of caller variation.
            if context not in (0,owner,first['uid']):raise ValueError('Foreign bank transfer context')
            from els_server.domain.cartridge_registration_rules import require_unbound
            from els_server.storage.cartridge_transitions import detach_for_transition
            # Only a move INTO shared bank may compose native D52. Private bank,
            # pet storage and all other destructive paths retain manual removal.
            for item,point in ((first,destination),(second,source)):
                if item:
                    require_current(item)
                    if point[0]!=16:require_unbound(db,item['uid'])
            if destination[0] in (8,16):require_storable(first,destination[0])
            if second and source[0] in (8,16):require_storable(second,source[0])
            if destination[0] not in (8,16) and destination[0]!=bag_group(first):
                raise ValueError('Bank withdrawal has wrong item tab')
            if second and source[0] not in (8,16) and source[0]!=bag_group(second):
                raise ValueError('Bank swap has wrong item tab')
            from els_server.domain.cartridge_selection_box import BOX
            if first['template']==BOX and quantity!=first['count']:
                raise ValueError('Cartridge box bank move retains whole original count')
            # Stack only identical complete states, excluding UID and position.
            signature=lambda i:{k:v for k,v in i.items() if k not in ('uid','group','slot','count')}
            same_stack=second is not None and signature(first)==signature(second)
            if same_stack and template not in TEMPLATE_MAX_STACKS:raise ValueError('Retained item has no ordinary stack authority')
            merging=same_stack and TEMPLATE_MAX_STACKS[template]>1
            if merging and second['count']+quantity>TEMPLATE_MAX_STACKS[template]:raise ValueError('Bank stack overflow')
            if second and not merging and quantity!=first['count']:raise ValueError('Partial bank transfer cannot swap')
            # Native bank moves test both the direct deposit and the bag side of a swap.
            if source[0] not in (8,16):outgoing=first
            elif destination[0] not in (8,16) and not merging:outgoing=second
            else:outgoing=None
            if outgoing is not None:
                from els_server.storage.equipment_page_state import require_not_saved
                require_not_saved(db,owner,(outgoing['uid'],))
            # All ordinary transfer qualification above must pass first. Both
            # detach receipts and all bank/inventory changes share this transaction.
            first=detach_for_transition(db,owner,first,operation,'shared-bank') if destination[0]==16 else first
            second=detach_for_transition(db,owner,second,operation,'shared-bank') if second and source[0]==16 else second
            delete(db,owner,source,first)
            if second:delete(db,owner,destination,second)
            remaining=dict(first,count=first['count']-quantity) if quantity<first['count'] else None
            if merging:moved=dict(second,count=second['count']+quantity)
            else:moved=dict(first,count=quantity,uid=next_uid(db) if remaining else first['uid'])
            moved=relocate(second if merging else first,moved)
            swapped=second if second and not merging else remaining
            if swapped:put(db,owner,source,swapped)
            put(db,owner,destination,moved)
            with clock_stage('bank_transfer_read_after'):
                after=_transfer_items(db,owner,points,full=full)
                updated=_positions(after)
            wire=transfer_ack([(point,updated.get(point)) for point in points],kind=kind)
            with clock_stage('bank_transfer_receipt'):
                _commit(db,operation,digest,owner,kind,points,before,after)
            return wire


def sort(path,owner,payload,operation):
    if payload not in (struct.pack('>i',8),struct.pack('>i',16)):raise ValueError('Unsupported bank sort group')
    group=struct.unpack('>i',payload)[0]
    owner,digest=_identity(owner,0x372,payload,operation)
    with closing(sqlite3.connect(path,timeout=10)) as db:
        with write_transaction(db):
            require_active_character(db,owner);old=_previous(db,operation,digest)
            expire(db,owner)
            before=load(db,owner,group=group)
            if old is not None:return sort_ack(group,[e['item']['uid'] for e in before])
            # The response explicitly supplies ordering; never sort the live client
            # object's temporary slot numbers or merge dissimilar instance states.
            after=[dict(position=(group,n),item=e['item']) for n,e in enumerate(sorted(before,key=lambda e:(e['item']['template'],e['item']['uid'])))]
            ensure(db);table,key,identity=container(db,owner,group)
            db.execute(f'DELETE FROM {table} WHERE {key}=?',(identity,))
            for entry in after:put(db,owner,entry['position'],entry['item'])
            # 1987260 removes UIDs absent from this ordered vector; 1985130 then
            # writes its absolute slot indices. Re-adding rows would mark them NEW.
            wire=sort_ack(group,[e['item']['uid'] for e in after])
            _commit(db,operation,digest,owner,0x372,[(group,n) for n in range(capacity(db,owner,group))],before,after)
            return wire


def quote(path,owner,group):
    with closing(sqlite3.connect(path,timeout=10)) as db:
        db.execute('BEGIN');current=capacity(db,owner,group)
        return current,expansion_cost(group,current)


def set_capacity(db,owner,group,value):
    if not db.in_transaction or value not in TIERS or value<=capacity(db,owner,group):
        raise ValueError('Invalid bank membership upgrade')
    db.execute('''CREATE TABLE IF NOT EXISTS bank_capacities (
        bank_group INTEGER NOT NULL CHECK(bank_group IN (8,16)),
        identity INTEGER NOT NULL,capacity INTEGER NOT NULL CHECK(capacity IN (8,16,24,32,40,48)),
        PRIMARY KEY(bank_group,identity))''')
    identity=container(db,owner,group)[2]
    db.execute('INSERT INTO bank_capacities VALUES (?,?,?) ON CONFLICT(bank_group,identity) DO UPDATE SET capacity=excluded.capacity',(group,identity,value))


def expand(path,owner,group,payload,operation,expected=None):
    from els_server.protocol.bank_messages import expansion_ack
    from els_server.storage.npc_trade import balances,charge
    if payload or group not in (8,16):raise ValueError('Invalid bank expansion request')
    kind=0x475 if group==8 else 0x54d
    owner,digest=_identity(owner,kind,payload,operation)
    with closing(sqlite3.connect(path,timeout=10)) as db:
        with write_transaction(db):
            require_active_character(db,owner);account_for(db,owner)
            old=_previous(db,operation,digest);balance=balances(db,owner)
            if old is not None:return expansion_ack(group,balance['ed'])
            current=capacity(db,owner,group);cost=expansion_cost(group,current)
            if expected!=(current,cost):raise ValueError('Bank expansion quote is missing or changed')
            ed=charge(db,owner,balance,cost)
            set_capacity(db,owner,group,current+8)
            wire=expansion_ack(group,ed,8)
            _commit(db,operation,digest,owner,kind,[],[dict(group=group,capacity=current)],[dict(group=group,capacity=current+8)])
            return wire


def contents(path,owner,group):
    from els_server.protocol.bank_messages import contents_ack
    from els_server.storage.bank_money import balance as money_balance
    with closing(sqlite3.connect(path,timeout=10)) as db:
        db.execute('BEGIN');entries=load(db,owner,group=group)
        # Clear positions before restoring the map, including slots from
        # which a sibling character withdrew while this connection was away.
        empty=[((group,n),None) for n in range(capacity(db,owner,group))]
        return [Event(0x201,kind=0x105,payload=transfer_ack(empty)),
            Event(0x201,kind=0x26b if group==8 else 0x550,payload=contents_ack(entries,ed=money_balance(db,owner)[0] if group==16 else None))]

from els_server.storage.read_scope import snapshot_connection

from els_server.storage.sqlite_timing import write_transaction
