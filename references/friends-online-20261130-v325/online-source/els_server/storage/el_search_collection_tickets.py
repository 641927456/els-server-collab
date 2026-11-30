"""Use a collection book, synergy timer ticket or page expansion coupon."""
import json,sqlite3,time
from contextlib import closing
from pathlib import Path
from els_server.domain.el_search_collection_tickets import BOOK,PAGE_EXPANSION,catalog,is_collection_item,CollectionTicketError
from els_server.storage.inventory_actions import _identity,_previous,_commit
from els_server.storage.inventory_state import load_items,owned_template
from els_server.storage.equipment_receipt_state import current_changes
from els_server.protocol.career_messages import use_request,use_ack
from els_server.protocol.el_search_collection_messages import notice
from els_server.protocol.protocol_codec import encode_event

TABLE='character_search_collection_synergy_time'
MAX_SECONDS=90*86400


def expiry(db,owner,account):
    from els_server.storage.el_search_collection import exists,identity
    identity(db,owner,account)
    if not exists(db,TABLE):return 0
    row=db.execute('SELECT account_id,expires_at,updated_at FROM character_search_collection_synergy_time WHERE owner=?',(owner,)).fetchone()
    if row is None:return 0
    if row[0]!=account or any(type(v)is not int or not 0<v<2**63 for v in row[1:]) or not 0<row[1]-row[2]<=MAX_SECONDS:
        raise ValueError('Collection synergy timer integrity')
    return row[1]


def _replies(db, owner, template, changes, ed, state, items, stamp, guard):
    events = [use_ack(changes, template, ed), notice(state)]
    if template == BOOK:
        from els_server.protocol.quest_messages import initialization
        from els_server.storage.seal_quests import _state
        events.append(initialization(_state(db, owner, items, now=stamp)))
    for event in events:
        encode_event(event)
    guard(db)
    return events


def use(path,owner,account,payload,operation,guard,*,now=None,replay_only=False,timeout=10):
    source=use_request(payload)
    owner,digest=_identity(owner,0x219,str(account).encode()+b':collection-ticket:'+payload,operation)
    if not callable(guard):raise ValueError('Collection ticket actor guard')
    from els_server.storage.el_search_collection import snapshot,identity
    from els_server.storage.item_actor import require_active_character
    mode = 'ro' if replay_only else 'rw'
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+f'?mode={mode}',uri=True,timeout=timeout))as db,db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN' if replay_only else 'BEGIN IMMEDIATE')
        guard(db);require_active_character(db,owner);identity(db,owner,account)
        stamp=int(time.time())if now is None else now
        if type(stamp)is not int or not 0<stamp<2**63-MAX_SECONDS:raise ValueError('Collection ticket clock')
        old=_previous(db,operation,digest)
        if old is None:
            if replay_only:
                raise ValueError('Collection ticket receipt is unavailable')
            template = owned_template(db, owner, source)
            if not is_collection_item(template):
                return None
        else:
            proof=json.loads(db.execute('SELECT before_json FROM inventory_action_receipts WHERE operation_id=?',(operation,)).fetchone()[0])
            if len(proof)!=1 or proof[0]['uid']!=source or not is_collection_item(proof[0]['template']):
                raise ValueError('Collection item receipt source')
            template = proof[0]['template']
        state = None
        if old is not None or template != BOOK:
            state = snapshot(db, owner, account)
            if state is None or not state['active']:
                raise CollectionTicketError(2487,'Open the El Search Party Collection before using a synergy ticket')
        if template == PAGE_EXPANSION:
            # A fresh coupon only needs its own item. A committed coupon
            # confirmation loads the current affected slots via current_changes.
            items = None if old is not None else load_items(db, owner, item_uid=source)
        else:
            items = load_items(db, owner)
        ed,revision=db.execute('SELECT ed,revision FROM reward_balances WHERE uid=?',(owner,)).fetchone()
        if old is not None:
            if template not in (BOOK, PAGE_EXPANSION) and not state['expiry']:
                raise ValueError('Collection ticket receipt state')
            changes = current_changes(db, operation, owner, 0x219, old, items)
            return _replies(db, owner, template, changes, ed, state, items, stamp, guard)
        item=next((i for i in items if i['uid']==source),None)
        if not 0<=revision<2**63-1:raise ValueError('Collection ticket inventory revision')
        if template == PAGE_EXPANSION:
            from els_server.storage.collection_synergy import consume_page_coupon
            consume_page_coupon(db, owner, account, state, item, stamp)
            position = (item['group'], item['slot'])
            db.execute('UPDATE reward_balances SET revision=revision+1 WHERE uid=?', (owner,))
            state = snapshot(db, owner, account)
            events = _replies(db, owner, template, [(position, None)], ed, state, items, stamp, guard)
            _commit(db, operation, digest, owner, 0x219, [position], [item], [])
            return events
        if item['group']!=4 or item['metadata']!=0 or item.get('sealed',False):raise ValueError('Collection ticket owned bag')
        from els_server.domain.item_expiration import require_current
        from els_server.domain.item_locks import require_unlocked
        require_current(item,now=stamp);require_unlocked(item,now=stamp)
        if template == BOOK:
            from els_server.storage.el_search_collection import activate
            from els_server.storage.seal_quests import load_character
            character = load_character(db, owner, account, identity_only=True)
            artifact = db.execute('SELECT template,evolution,level,experience,potentials FROM character_artifacts WHERE uid=?', (owner,)).fetchone()
            character['artifact'] = dict(template=artifact[0],evolution=artifact[1],level=artifact[2],experience=artifact[3],potentials=json.loads(artifact[4])) if artifact else None
            state = activate(db, owner, account, character, stamp, using_book=True)
        else:
            updated=max(stamp,state['expiry'])+catalog()[template]
            if updated>stamp+MAX_SECONDS:raise CollectionTicketError(2489,'Collection synergy duration cannot exceed90days')
            db.execute('CREATE TABLE IF NOT EXISTS character_search_collection_synergy_time (owner INTEGER PRIMARY KEY REFERENCES characters(uid),account_id INTEGER NOT NULL CHECK(account_id>0),expires_at INTEGER NOT NULL CHECK(expires_at>0),updated_at INTEGER NOT NULL CHECK(updated_at>0))')
            db.execute('INSERT INTO character_search_collection_synergy_time VALUES (?,?,?,?) ON CONFLICT(owner) DO UPDATE SET expires_at=excluded.expires_at,updated_at=excluded.updated_at',(owner,account,updated,stamp))
            state = snapshot(db, owner, account)
        remaining=dict(item,count=item['count']-1)if item['count']>1 else None
        if remaining:db.execute('UPDATE inventory_items SET count=count-1 WHERE uid=? AND owner=?',(source,owner))
        else:
            from els_server.storage.item_instances import remove
            remove(db,owner,item)
        db.execute('UPDATE reward_balances SET revision=revision+1 WHERE uid=?',(owner,))
        position=(item['group'],item['slot'])
        if template == BOOK:
            items = [row for row in items if row['uid'] != source]
        events = _replies(db, owner, template, [(position, remaining)], ed, state, items, stamp, guard)
        _commit(db,operation,digest,owner,0x219,[position],[item],[remaining]if remaining else [])
        return events
