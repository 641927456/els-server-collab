"""Four select tickets for new723680 boxes, authorized2026-11-01.

Historical ordinary-scroll reconciliation retains its original receipt meaning.
Not recovered CN event contents. No installer or player migration.
"""
import json,sqlite3,struct
from els_server.storage.inventory_receipt_images import is_paired, read_after
from contextlib import closing
from itertools import product
from time import monotonic
from els_server.storage.inventory_state import load_items,grant_items
from els_server.storage.inventory_actions import _identity
from els_server.storage.item_actor import require_active_character
from els_server.domain.boosting_2026_participation_gear import BOX,outputs_for
from els_server.protocol.protocol_codec import encode_event
from els_server.performance import clock_stage
from els_server.storage.equipment_receipt_state import current_slot_changes
from els_server.storage.inventory_management import _updates

POLICY_ENABLED=True
LEGACY_POLICY_ENABLED=True
POLICY='user-authorized-723680-four-normal118259-20261024-v1'
AUTHORIZATION_SHA256='c66bced1e4f397a6746fbede01e9bff973d97364252aa18533db79a4c1ce4441'
SCROLL=118259
SELECT_TICKET=718666

def actor(db,owner,account_id,prepare):
    if not callable(prepare):raise ValueError('Current selected lease callback required')
    prepare(db);require_active_character(db,owner)
    from els_server.storage.profession_state import require_owner
    require_owner(db,owner,account_id)
    row=db.execute('SELECT unit_class FROM characters WHERE uid=?',(owner,)).fetchone()
    if row is None:raise ValueError('Gift scroll current owner')
    return row[0]

def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS boosting2026_gear_scroll_receipts(
        original_operation TEXT PRIMARY KEY,owner INTEGER NOT NULL,
        request_hash TEXT NOT NULL,source_uids_json TEXT NOT NULL,
        positions_json TEXT NOT NULL,before_json TEXT NOT NULL,after_json TEXT NOT NULL)''')

def grant(db,owner,operation,digest,uids,*,template=SCROLL,quantity=4):
    ensure(db)
    if db.execute('SELECT 1 FROM boosting2026_gear_scroll_receipts WHERE original_operation=?',(operation,)).fetchone():
        raise ValueError('Gift scroll supplement already recorded')
    before=load_items(db,owner)
    from els_server.domain.inventory_items import VERIFIED_TEMPLATES,TEMPLATE_BAG_GROUPS
    changed=grant_items(db,[dict(template=template,metadata=VERIFIED_TEMPLATES[template],group=TEMPLATE_BAG_GROUPS[template],quantity=min(999,quantity-offset))for offset in range(0,quantity,999)],owner)
    after=load_items(db,owner);positions=[(i['group'],i['slot'])for i in changed]
    db.execute('INSERT INTO boosting2026_gear_scroll_receipts VALUES(?,?,?,?,?,?,?)',
        (operation,owner,digest,json.dumps(sorted(uids)),json.dumps(positions),json.dumps(before,sort_keys=True),json.dumps(after,sort_keys=True)))
    return positions

def attach_new(db,owner,account_id,operation,digest,uids,prepare,*,openings=1):
    if not POLICY_ENABLED:return []
    actor(db,owner,account_id,prepare)
    if len(uids)!=4*openings or len(set(uids))!=4*openings:raise ValueError('Complete new armor sets required')
    return grant(db,owner,operation,digest,uids,template=SELECT_TICKET,quantity=4*openings)

def legacy_proof(db,owner,account_id,operation,prepare):
    cls=actor(db,owner,account_id,prepare)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='inventory_action_receipts'").fetchone():raise ValueError('No historical cube receipt')
    row=db.execute('SELECT request_hash,owner,kind,positions_json,before_json,after_json FROM inventory_action_receipts WHERE operation_id=?',(operation,)).fetchone()
    return _legacy_proof_row(owner,cls,operation,row)


def _legacy_request_matches(owner,operation,uid,digest):
    prefix=struct.pack('>i',BOX)
    return any(digest==_identity(owner,0x196,prefix+struct.pack('>QBBBIi',uid,*flags,0,0),operation)[1]
               for flags in product((0,1),repeat=3))


def _legacy_proof_row(owner,cls,operation,row,*,decoded_before=None):
    """Pure classification of one receipt from the caller's SQL snapshot."""
    if row is None or row[1:3]!=(owner,0x196):raise ValueError('Historical cube owner/kind')
    before=json.loads(row[4]) if decoded_before is None else decoded_before
    after=json.loads(read_after(row[4],row[5]))
    old={i['uid']:i for i in before};new={i['uid']:i for i in after}
    if len(old)!=len(before)or len(new)!=len(after):raise ValueError('Duplicate historical inventory UIDs')
    consumed=[i for u,i in old.items()if i['template']==BOX and (u not in new or new[u].get('count')==i['count']-1)]
    if len(consumed)!=1:raise ValueError('Exactly one historical723680 decrement required')
    box=consumed[0]
    if box['group']!=4 or box['count']<1:raise ValueError('Historical box shape')
    remaining=dict(box,count=box['count']-1)if box['count']>1 else None
    if new.get(box['uid'])!=remaining:raise ValueError('Historical box decrement changed fields')
    if not _legacy_request_matches(owner,operation,box['uid'],row[0]):
        raise ValueError('Historical request is not exact723680 use')
    added=[i for u,i in new.items()if u not in old];outputs=outputs_for(cls)
    if len(added)!=4 or {i['template']for i in added}!={r['template']for r in outputs}:raise ValueError('Four original role output UIDs required')
    for i in added:
        out=next(r for r in outputs if r['template']==i['template'])
        if i['metadata']!=1 or i['group']!=1 or i['count']!=1 or i.get('enhancement')!=11 or i.get('durability')!=10000 or i.get('reforge')!=[21,100,0]or i.get('option_groups')!={'13':list(out['reforge_options'])}:raise ValueError('Historical armor not exact blank gift output')
    for u,i in old.items():
        if u!=box['uid']and new.get(u)!=i:raise ValueError('Historical unrelated inventory mutation')
    points=[tuple(p)for p in json.loads(row[3])]
    if set(points)!={(box['group'],box['slot']),*((i['group'],i['slot'])for i in added)}or len(points)!=5:raise ValueError('Historical cube affected positions')
    return row[0],added

def _supplement_receipt(db, operation):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='boosting2026_gear_scroll_receipts'").fetchone():
        return None
    return db.execute('SELECT owner,request_hash,source_uids_json,positions_json,before_json,after_json '
                      'FROM boosting2026_gear_scroll_receipts WHERE original_operation=?',(operation,)).fetchone()


def _updates_checked(changes):
    events=_updates(changes)
    for event in events:encode_event(event)
    return events


def _replay(db, owner, digest, originals, receipt):
    with clock_stage('town_entry_legacy_replay'):
        if receipt[:3]!=(owner,digest,json.dumps(sorted(i['uid'] for i in originals))):
            raise ValueError('Supplement receipt identity conflict')
        before,after=(json.loads(raw) for raw in receipt[4:])
        affected={i['uid'] for i in before+after if i['template']==SCROLL}
        positions=[tuple(p) for p in json.loads(receipt[3])]
        return _updates_checked(current_slot_changes(db,owner,positions,affected))


def supplement(path,owner,account_id,original_operation,*,prepare,timeout=10):
    """Reconcile one exact historical receipt, with an authoritative write for a new grant."""
    if not LEGACY_POLICY_ENABLED:raise ValueError('Local reconciliation policy is disabled')
    with closing(sqlite3.connect(path,timeout=timeout)) as db,db:
        db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
        prior=_supplement_receipt(db,original_operation)
        if prior is not None:
            digest,originals=legacy_proof(db,owner,account_id,original_operation,prepare)
            events=_replay(db,owner,digest,originals,prior)
            actor(db,owner,account_id,prepare)
            return events
        db.rollback()
        db.execute('PRAGMA query_only=OFF');db.execute('PRAGMA foreign_keys=ON')
        with clock_stage('town_entry_legacy_write'):
            db.execute('BEGIN IMMEDIATE')
            digest,originals=legacy_proof(db,owner,account_id,original_operation,prepare)
            prior=_supplement_receipt(db,original_operation)
            if prior is not None:
                events=_replay(db,owner,digest,originals,prior)
            else:
                uids=tuple(i['uid'] for i in originals)
                current={i['uid']:i for i in load_items(db,owner,item_uids=uids)}
                for old in originals:
                    now=current.get(old['uid'])
                    if now is None or now['group']!=1 or {k:v for k,v in now.items() if k!='slot'}!={k:v for k,v in old.items() if k!='slot'}:
                        raise ValueError('Original deficient armor no longer owned unchanged in bag')
                positions=grant(db,owner,original_operation,digest,uids)
                balance=db.execute('SELECT revision FROM reward_balances WHERE uid=?',(owner,)).fetchone()
                if balance is None or balance[0]>=2**63-1:raise ValueError('Gift supplement revision bound')
                db.execute('UPDATE reward_balances SET revision=revision+1 WHERE uid=?',(owner,))
                events=_updates_checked(current_slot_changes(db,owner,positions,set()))
            actor(db,owner,account_id,prepare)
            with clock_stage('town_entry_legacy_commit'):
                db.commit()
            return events


def _discovery_source(db,operation,owner,request_hash,slot):
    saved=db.execute('SELECT before_json FROM inventory_action_receipts '
                     'WHERE operation_id=? AND json_valid(before_json)',(operation,)).fetchone()
    if saved is None:return None
    before=json.loads(saved[0])
    if not isinstance(before,list):return None
    for item in before:
        if (not isinstance(item,dict) or item.get('template')!=BOX
                or item.get('group')!=4 or item.get('slot')!=slot):continue
        uid=item.get('uid')
        if isinstance(uid,int) and 0<=uid<2**64 and _legacy_request_matches(owner,operation,uid,request_hash):
            return before
    return None


def _reconcile_grants(path, owner, account_id, prepare, pending):
    answer = []
    for index, operation in enumerate(pending):
        try:
            answer.extend(supplement(path, owner, account_id, operation, prepare=prepare, timeout=0))
        except (ValueError, KeyError, TypeError):
            continue
        except sqlite3.OperationalError as error:
            if (getattr(error, 'sqlite_errorcode', 0) & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return answer, pending[index:]
    return answer, ()


def periodic(session):
    deferred = getattr(session, '_legacy_gear_grants', None)
    if deferred is None:
        return []
    account, lease, pending, retry_at = deferred
    if session.account is not account or session.shop_session_id != lease:
        session._legacy_gear_grants = None
        return []
    if session.phase != 'town_ready' or monotonic() < retry_at:
        return []
    from els_server.domain.tenebros_capacity_flow import selected
    try:
        path, owner, account_id, prepare = selected(session)
    except ValueError:
        session._legacy_gear_grants = None
        return []
    answer, remaining = _reconcile_grants(path, owner, account_id, prepare, pending)
    session._legacy_gear_grants = (account, lease, remaining, monotonic() + 1.) if remaining else None
    return answer


def reconcile_selected(session):
    """Normal successful 227 arrival. Replay a committed prefix from one snapshot."""
    if not LEGACY_POLICY_ENABLED:return []
    from els_server.domain.tenebros_capacity_flow import selected
    from els_server.storage.read_scope import snapshot_connection
    with clock_stage('town_entry_legacy_authority'):
        path,owner,account_id,prepare=selected(session)
    answer=[]
    pending=[]
    with snapshot_connection(path) as db:
        db.execute('BEGIN')
        with clock_stage('town_entry_legacy_authority'):
            cls=actor(db,owner,account_id,prepare)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='inventory_action_receipts'").fetchone():return []
        with clock_stage('town_entry_legacy_discovery'):
            with clock_stage('town_legacy_receipt_headers'):
                # The cap includes every original use, even unrelated cubes.
                count=db.execute('SELECT COUNT(*) FROM (SELECT 1 FROM inventory_action_receipts '
                                 'WHERE owner=? AND kind=? LIMIT 65)',(owner,0x196)).fetchone()[0]
                if count>64:return []
                candidates=db.execute('SELECT operation_id,request_hash,positions_json FROM inventory_action_receipts '
                                      'WHERE owner=? AND kind=? ORDER BY operation_id',(owner,0x196)) if count else ()
                slots=[]
                for operation,request_hash,positions in candidates:
                    try:
                        points=json.loads(positions)
                        if not isinstance(points,list) or len(points)!=5:continue
                        groups=[point[0] for point in points if isinstance(point,list) and len(point)==2]
                    except (TypeError,ValueError):continue
                    if groups.count(1)==4 and groups.count(4)==1:
                        slots.append((operation,request_hash,positions,points[groups.index(4)][1]))
        for operation,request_hash,positions,slot in slots:
            try:
                with clock_stage('town_legacy_receipt_identity'):
                    before=_discovery_source(db,operation,owner,request_hash,slot)
                if before is None:continue
                with clock_stage('town_legacy_receipt_proof'):
                    after,=db.execute('SELECT after_json FROM inventory_action_receipts WHERE operation_id=?',
                                      (operation,)).fetchone()
                    original = None
                    if is_paired(after):
                        original, = db.execute('SELECT before_json FROM inventory_action_receipts WHERE operation_id=?',
                                               (operation,)).fetchone()
                    row=(request_hash,owner,0x196,positions,original,after)
                    digest,originals=_legacy_proof_row(owner,cls,operation,row,decoded_before=before)
                if not pending:
                    prior=_supplement_receipt(db,operation)
                    if prior is not None:
                        answer.extend(_replay(db,owner,digest,originals,prior))
                        continue
                # Processing this grant can change the slots seen by later receipts.
                pending.append(operation)
            except (ValueError,KeyError,TypeError):continue
        with clock_stage('town_entry_legacy_authority'):
            prepare(db)
    if pending:
        grants, remaining = _reconcile_grants(path, owner, account_id, prepare, tuple(pending))
        answer.extend(grants)
        # A supplemental award can wait for the next town tick. The scene-ready reply cannot.
        if remaining or getattr(session, '_legacy_gear_grants', None) is not None:
            session._legacy_gear_grants = (
                (session.account, session.shop_session_id, remaining, monotonic() + 1.) if remaining else None)
    return answer
