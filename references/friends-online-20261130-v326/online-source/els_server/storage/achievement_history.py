"""Trusted progress facts from existing authorities and committed history."""
from collections import OrderedDict
from functools import lru_cache
from sys import getsizeof
from threading import Lock
import hashlib,json,struct

from els_server.performance import clock_stage
from els_server.storage.inventory_receipt_images import read_images

TABLES=('native_player_trades','player_mail_receipts','fishing_attempts','pet_expedition_receipts','native_guild_actions','native_guild_operations_v2','native_guild_quest_facts_v2','inventory_action_receipts','resonance2026_reset_receipts','profession_anvil_receipts','consumable_uses','known_resurrection_spends','native_couple_pairs_v1','native_couple_closures_v1','native_wedding_bookings','native_wedding_ceremonies','dungeon_records','reward_receipts','official_pvp_profiles','native_achievement_operations')


def present(db):
    return {r[0]for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'AND name IN("
        +','.join('?'for _ in TABLES)+')',TABLES)}


def record_play_day(db,account,owner,now):
    """Approved UTC+8 calendar date, once per account; caller owns the SQL."""
    day=(now+28800)//86400
    _account_source(db,account,owner,'play-day',day,dict(day=day))
    return day



def play_day_recorded(db,account,owner,now):
    """Validate the committed account/day receipt without creating tables."""
    from els_server.storage import achievements as state
    state._actor(db,account,owner)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'AND name='native_achievement_operations'").fetchone()is None:return False
    day=(now+28800)//86400;operation=f'play-day:{account}:{day}'
    old=db.execute('SELECT owner FROM native_achievement_operations WHERE operation=?',(operation,)).fetchone()
    if old is None:return False
    # The original account source permits a sibling's historical owner.
    _,previous=state._operation(db,account,old[0],'play-day',dict(day=day),operation)
    return previous==dict(day=day)


def record_notebook(db,account,owner,npc):
    _account_source(db,account,owner,'noah-note',npc,dict(npc=npc))


def record_guild_banner(db,account,owner,guild,session,sequence):
    # Only the accepted F1 false-to-visible producer calls this in its SQL.
    _account_source(db,account,owner,'guild-banner',f'{owner}:{session}:{sequence}',dict(guild=guild))


def _account_source(db,account,owner,kind,key,payload):
    from els_server.storage import achievements as state
    state._actor(db,account,owner);state.ensure(db);operation=f'{kind}:{account}:{key}'
    # A sibling can reuse a source originally recorded by another role.
    old=db.execute('SELECT owner FROM native_achievement_operations WHERE operation=?',(operation,)).fetchone()
    digest,previous=state._operation(db,account,old[0]if old else owner,kind,payload,operation)
    if previous is None:state._save(db,account,owner,kind,digest,operation,payload)


def ensure_indexes(db):
    # Called from achievement persistence, not its read-only source projector.
    tables=present(db)
    if 'native_player_trades'in tables:
        db.execute("CREATE INDEX IF NOT EXISTS native_achievement_trade_account_a ON native_player_trades(json_extract(ledger_json,'$[0].account'))")
        db.execute("CREATE INDEX IF NOT EXISTS native_achievement_trade_account_b ON native_player_trades(json_extract(ledger_json,'$[1].account'))")
    if 'player_mail_receipts'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_post_sender ON player_mail_receipts(account_id)')
    if 'fishing_attempts'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_fishing_account ON fishing_attempts(account,caught,fish)')
    if 'pet_expedition_receipts'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_expedition_account ON pet_expedition_receipts(account,action)')
    if 'native_guild_actions'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_guild_owner_kind ON native_guild_actions(owner,kind)')
    if 'native_guild_operations_v2'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_guild_operation_owner_kind ON native_guild_operations_v2(owner,kind)')
    if 'native_guild_quest_facts_v2'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_guild_fact_owner ON native_guild_quest_facts_v2(owner)')
    if 'resonance2026_reset_receipts'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_reset_account ON resonance2026_reset_receipts(account)')
    if 'profession_anvil_receipts'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_anvil_account ON profession_anvil_receipts(account_id)')
    if 'consumable_uses'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_consumable_owner_template ON consumable_uses(owner,template)')
    if 'official_pvp_profiles'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_pvp_profile_account ON official_pvp_profiles(account_id,policy)')
    if 'reward_receipts'in tables:
        # The original JSON contract omits owner only for uid1001. The
        # partial expression index serves account/dungeon counts directly.
        db.execute("CREATE INDEX IF NOT EXISTS native_achievement_clear_owner_dungeon ON reward_receipts("
            "COALESCE(json_extract(grant_json,'$.owner'),1001),json_extract(grant_json,'$.dungeon_clear[0]')) "
            "WHERE json_type(grant_json,'$.dungeon_clear')='array'")
    if 'native_achievement_operations'in tables:
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_operation_account_kind ON native_achievement_operations(account_id,kind)')
        db.execute('CREATE INDEX IF NOT EXISTS native_achievement_operation_receipt_cover '
                   'ON native_achievement_operations(account_id,kind,result_json,owner,operation,digest) '
                   'WHERE kind IN ('+_RECEIPT_FACT_KINDS_SQL+')')


def couple_duration(db,account,now):
    """Human rule: longest separate couple or marriage period, in full24h days."""
    tables=present(db)
    if 'native_couple_pairs_v1'not in tables:return 0,None
    closure='LEFT JOIN native_couple_closures_v1 x ON x.pair_id=p.id'if 'native_couple_closures_v1'in tables else ''
    closed='x.created_at'if closure else 'NULL'
    married=''
    if {'native_wedding_bookings','native_wedding_ceremonies'}<=tables:
        married="LEFT JOIN(SELECT b.pair_id,MIN(c.at)AS at FROM native_wedding_ceremonies c "\
            "JOIN native_wedding_bookings b ON b.id=c.reservation AND b.pair_id=c.pair_id "\
            "WHERE b.finished_at=c.at AND b.canceled_at IS NULL GROUP BY b.pair_id)m ON m.pair_id=p.id"
    wedding='m.at'if married else 'NULL'
    days=0;active=[]
    for start,end,marriage in db.execute('SELECT p.created_at,'+closed+','+wedding+
            ' FROM native_couple_pairs_v1 p '+closure+' '+married+
            ' WHERE (p.a_account=? OR p.b_account=?) AND '+_couple_only(),(account,account)):
        terminal=now if end is None else min(now,end)
        dating_end=terminal if marriage is None else min(terminal,marriage)
        days=max(days,max(0,dating_end-start)//86400)
        if marriage is not None and marriage<=terminal:days=max(days,(terminal-marriage)//86400)
        if end is None or end>now:active.append(marriage if marriage is not None and marriage<=now else start)
    return days,min(active)if active else None


def _couple_only():
    # The last twelve bytes of the immutable proposal encode the relation
    # type at byte -11. The original couple achievement excludes partners.
    return "EXISTS(SELECT 1 FROM native_couple_actions_v1 proposal WHERE proposal.operation=p.proposal " \
           "AND substr(proposal.payload,-11,4)=X'00000001')"


def _receipt_units(before,after,template=None):
    decoded_after=json.loads(after)
    return _spent_units(json.loads(before),decoded_after,template)


def _spent_units(before,after,template=None):
    remaining={item['uid']:item['count']for item in after}
    return sum(max(0,item['count']-remaining.get(item['uid'],0))for item in before
               if template is None or item['template']==template)


INVENTORY_PROGRESS='inventory-progress'
INVENTORY_CONDITIONS={0xea:{34},0x5ff:{32},0x718:{16},0x6e7:{60}}
ACHIEVEMENT_RECEIPT_KINDS_SQL=','.join(str(kind) for kind in sorted((*INVENTORY_CONDITIONS,0x1c4)))
_COVERED_RECEIPT_KINDS=f'a.kind IN ({ACHIEVEMENT_RECEIPT_KINDS_SQL})'
# Keep the outer receipt seek covered. Only missing facts join the original
# bag row, and both old snapshots share that one row lookup.
_LEGACY_RECEIPT_JOIN=('LEFT JOIN inventory_action_receipts b '
                      'ON b.rowid=CASE WHEN f.operation IS NULL THEN a.rowid END ')

# Selection, arrival and reconciliation can consume the same wide legacy
# snapshots. Cache only their small projections. The current transaction still
# binds the receipt to its owner, kind and any existing written fact.
_legacy_facts = OrderedDict()
_legacy_facts_lock = Lock()
_LEGACY_FACT_LIMIT = 1024

# Receipt snapshots are server-generated lists of distinct inventory UIDs.
# Project just the enhancement edges in SQLite before decoding item extras.
_LEGACY_ENHANCEMENTS = """
    WITH target AS MATERIALIZED (
        SELECT key AS position,json_extract(value,'$.uid') AS uid,
               json_extract(value,'$.enhancement') AS level
        FROM jsonb_each(?2)
        WHERE json_extract(value,'$.enhancement') IN (10,11,12,13)
    ), previous AS MATERIALIZED (
        SELECT json_extract(value,'$.uid') AS uid,
               COALESCE(json_extract(value,'$.enhancement'),0) AS level
        FROM jsonb_each(?1)
        WHERE json_extract(value,'$.uid') IN (SELECT uid FROM target)
    )
    SELECT target.level,COUNT(*) FROM target JOIN previous USING (uid)
    WHERE target.level>previous.level
    GROUP BY target.level ORDER BY MIN(target.position)
"""


class ReceiptPreview:
    """Request-local results shared with its writer after exact source comparison."""

    def __init__(self, *, reuse_history=False):
        self.remaining = 8 * 1024 * 1024
        self.facts = {}
        self.compact = {}
        self.reuse_history = reuse_history
        self.history = None

    def read_history(self, db, account, condition_types, tables, remember, prime_legacy):
        if 'native_achievement_operations' not in tables:
            return None
        kinds = [kind for kind, values in INVENTORY_CONDITIONS.items() if values & condition_types]
        receipt_kinds = (*kinds, 0x1c4) if 45 in condition_types else tuple(kinds)
        inputs = _arrival_receipt_inputs(db, account, receipt_kinds)
        if inputs is None:
            return None
        key = account, frozenset(condition_types), inputs
        if self.history is not None and self.history[0] == key:
            with clock_stage('achievement_receipt_history_reused'):
                _, result, legacy = self.history
                _remember_history(db, remember, legacy)
                return result
        legacy = []
        inventory = (row for row in inputs if row[2] != 0x1c4)
        with clock_stage('achievement_inventory_receipts'):
            result = _inventory_progress(db,account,condition_types,tables,legacy.extend,prime_legacy,self,
                                         verified_rows=inventory)
        if 45 in condition_types:
            socket = ((op, owner, digest, _socket_fact_value(db, raw) if raw is not None else None,
                       before, after)
                      for op, owner, kind, digest, raw, before, after in inputs if kind == 0x1c4)
            with clock_stage('achievement_socket_receipts'):
                result[(45,0)] = _socket_units(db,account,tables,legacy.extend,prime_legacy,self,
                                              verified_rows=socket)
        self.history = key, result, legacy
        _remember_history(db, remember, legacy)
        return result

    def decode_enhancement(self, raw):
        if raw in self.compact:return self.compact[raw]
        fact=json.loads(raw)
        if len(raw)<=128 and len(self.compact)<32:
            self.compact[raw]=fact
        return fact

    def project(self, projector, kind, owner, operation, request_hash, before, after):
        key = (kind, owner, operation, request_hash)
        previous = self.facts.get(key)
        if previous is not None and previous[0] == before and previous[1] == after:
            with clock_stage('achievement_preview_receipt_reused'):
                return previous[2]
        fact = projector(kind, owner, operation, request_hash, before, after)
        cost = getsizeof(before) + getsizeof(after) + getsizeof(fact) + 512
        if previous is None and cost <= self.remaining:
            self.remaining -= cost
            self.facts[key] = before, after, fact
        return fact


class _LegacyReceipts:
    """Reuse exact snapshots within a scan and compact facts after selection."""

    def __init__(self, db, account, prime, stage, preview=None):
        self.db = db
        self.account = account
        self.prime = prime
        self.stage = stage
        self.preview = preview
        self.previous = (None, None, None)

    def project(self, kind, owner, operation, request_hash, before, after):
        if self.preview is not None:
            return self.preview.project(self._project,kind,owner,operation,request_hash,before,after)
        return self._project(kind,owner,operation,request_hash,before,after)

    def _project(self, kind, owner, operation, request_hash, before, after):
        if (kind not in (0x5ff, 0x1c4) or type(before) is not str or type(after) is not str
                or len(before) + len(after) < 8192):
            return _decode_receipt_fact(kind, before, after)
        key = (self.account, owner, kind, operation, request_hash)
        with _legacy_facts_lock:
            cached = _legacy_facts.get(key)
            if cached is not None:
                _legacy_facts.move_to_end(key)

        old_after, old_items, old_digest = self.previous
        same_before = before == old_after
        unchanged = before == after
        before_digest = after_digest = None
        if cached is not None or self.prime:
            with clock_stage(self.stage + '_digest'):
                if same_before and old_digest is not None:
                    before_digest = old_digest
                else:
                    before_digest = hashlib.sha256(before.encode('utf8')).digest()
                after_digest = before_digest if unchanged else hashlib.sha256(after.encode('utf8')).digest()
            if cached is not None and cached[:2] == (before_digest, after_digest):
                self.previous = (after, old_items if same_before and unchanged else None, after_digest)
                return cached[2]

        after_items = None
        if kind == 0x5ff:
            with clock_stage(self.stage + '_decode'):
                fact = tuple((32, level, total) for level, total in
                             self.db.execute(_LEGACY_ENHANCEMENTS, (before, after)))
        else:
            with clock_stage(self.stage + '_decode'):
                before_items = old_items if same_before and old_items is not None else json.loads(before)
                after_items = before_items if unchanged else json.loads(after)
            with clock_stage(self.stage + '_projection'):
                fact = _spent_units(before_items, after_items)
        self.previous = (after, after_items, after_digest)
        if self.prime:
            with _legacy_facts_lock:
                _legacy_facts[key] = (before_digest, after_digest, fact)
                _legacy_facts.move_to_end(key)
                if len(_legacy_facts) > _LEGACY_FACT_LIMIT:
                    _legacy_facts.popitem(last=False)
        return fact


def _receipt_rows(db, sql, args, stage, batch_size=16):
    with clock_stage(stage):
        rows = db.execute(sql, args)
    while True:
        with clock_stage(stage):
            batch = rows.fetchmany(batch_size)
        if not batch:
            return
        yield from batch


def _decode_receipt_fact(kind, before, after):
    if kind == 0x1c4:
        return _receipt_units(before, after)
    before, after = map(json.loads, read_images(before, after))
    deltas = _inventory_deltas(kind, before, after)
    return tuple(tuple(delta) for delta in deltas) if kind == 0x5ff else deltas


def _inventory_deltas(kind,before,after):
    """The original projections, over the already committed instance lists."""
    result={}
    if kind==0xea:
        previous={item['uid']:item['count']for item in before}
        for item in after:
            key=(34,item['template']);added=max(0,item['count']-previous.get(item['uid'],0))
            result[key]=result.get(key,0)+added
    elif kind==0x5ff:
        previous={item['uid']:item.get('enhancement',0)for item in before}
        for item in after:
            level=item.get('enhancement',0);uid=item['uid']
            if level in(10,11,12,13)and uid in previous and level>previous[uid]:
                result[(32,level)]=result.get((32,level),0)+1
    else:
        remaining={item['uid']:item['count']for item in after}
        template=189800 if kind==0x718 else None
        result[(16,189800)if kind==0x718 else(60,0)]=sum(
            max(0,item['count']-remaining.get(item['uid'],0))for item in before
            if template is None or item['template']==template)
    return [[condition,parameter,value]for(condition,parameter),value in result.items()]


def _inventory_progress_row(account,owner,operation,digest,kind,deltas):
    return (f'{INVENTORY_PROGRESS}:{account}:{operation}',account,owner,
            f'{INVENTORY_PROGRESS}:{kind}',digest,json.dumps(deltas,separators=(',',':')))


def record_inventory_progress(db,owner,operation,digest,kind,before,after):
    if kind not in INVENTORY_CONDITIONS:return
    from els_server.storage import achievements as state
    account=db.execute('SELECT account_id FROM character_owners WHERE uid=?',(owner,)).fetchone()
    if account is None:raise ValueError('Inventory achievement receipt owner')
    if not state.exists(db):state.ensure(db)
    db.execute(_SPEND_INSERT,_inventory_progress_row(account[0],owner,operation,digest,kind,
                                                   _inventory_deltas(kind,before,after)))


def _socket_fact_value(db, value):
    # The producer writes a canonical integer. Preserve SQLite's original
    # JSON extraction and rejection semantics on every older value.
    if value.isascii() and value.isdecimal() and len(value) <= 10 and (len(value) == 1 or value[0] != '0'):
        return int(value)
    return db.execute("SELECT json_extract(?,'$')", (value,)).fetchone()[0]


def _receipt_rows_with_facts(db, account, kinds, *, socket=False):
    # Read compact facts in account-index order, then match them against
    # the authoritative receipts in the caller's same SQLite transaction.
    stage = 'achievement_socket_receipt_read' if socket else 'achievement_inventory_receipt_read'
    expected_kinds = {kind: SOCKET_SPEND if socket else f'{INVENTORY_PROGRESS}:{kind}' for kind in kinds}
    fact_kinds = tuple(expected_kinds.values())
    facts_sql = ('SELECT operation,owner,kind,digest,result_json FROM native_achievement_operations '
                 'WHERE account_id=? AND kind IN (' + ','.join('?' for _ in fact_kinds) + ')')
    prefix = f'{SOCKET_SPEND if socket else INVENTORY_PROGRESS}:{account}:'
    facts = {}
    for operation, owner, kind, digest, value in _receipt_rows(db, facts_sql, (account,*fact_kinds), stage, 128):
        if isinstance(operation, str) and operation.startswith(prefix):
            facts[operation[len(prefix):]] = (owner, kind, digest, value)
    sources = ('SELECT a.operation_id,a.owner,a.kind,a.request_hash,a.rowid '
               'FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid '
               'WHERE o.account_id=? AND ' + _COVERED_RECEIPT_KINDS + ' AND a.kind IN ('
               + ','.join('?' for _ in kinds) + ')')
    for operation, owner, kind, digest, rowid in _receipt_rows(db, sources, (account,*kinds), stage, 128):
        fact = facts.get(operation)
        if fact is not None and fact[0] == owner and fact[1] == expected_kinds[kind] and (socket or fact[2] == digest):
            value, before, after = fact[3], None, None
            if socket:
                value = _socket_fact_value(db, value)
        else:
            with clock_stage(stage):
                before, after = db.execute('SELECT before_json,after_json FROM inventory_action_receipts WHERE rowid=?',
                                           (rowid,)).fetchone()
            value = None
        if socket:
            yield operation, owner, digest, value, before, after
        else:
            yield operation, owner, kind, digest, value, before, after


def _grouped_enhancements(db,account,condition_types,remember,prime_legacy,preview):
    # Match the same original receipt, owner, kind and digest before grouping
    # immutable facts in SQLite. Only unmatched receipts load their bag JSON.
    scope=(" FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid"
           " LEFT JOIN native_achievement_operations f ON f.operation=?||':'||o.account_id||':'||a.operation_id"
           " AND f.account_id=o.account_id AND f.owner=a.owner AND f.kind=? AND f.digest=a.request_hash"
           " WHERE o.account_id=? AND a.kind=1535 AND "+_COVERED_RECEIPT_KINDS)
    arguments=(INVENTORY_PROGRESS,f'{INVENTORY_PROGRESS}:1535',account)
    with clock_stage('achievement_inventory_receipt_grouped'):
        groups=db.execute('SELECT f.result_json,COUNT(*)'+scope+' GROUP BY f.result_json',arguments).fetchall()
    result={};count=0;missing=0
    for raw,number in groups:
        count+=number
        if raw is None:
            missing=number
            continue
        try:deltas=preview.decode_enhancement(raw)
        except (ValueError,TypeError):return None
        if (not isinstance(deltas,list) or any(type(delta)is not list or len(delta)!=3
                or any(type(value)is not int for value in delta) for delta in deltas)):
            return None
        for condition,parameter,value in deltas:
            key=(condition,parameter)
            result[key]=result.get(key,0)+number*value
    if missing:
        reader=_LegacyReceipts(db,account,prime_legacy,'achievement_inventory_receipt',preview)
        query='SELECT a.operation_id,a.owner,a.request_hash,a.before_json,a.after_json'+scope+' AND f.operation IS NULL'
        legacy=[]
        for operation,owner,digest,before,after in _receipt_rows(db,query,arguments,'achievement_inventory_receipt_read'):
            deltas=reader.project(0x5ff,owner,operation,digest,before,after)
            for condition,parameter,value in deltas:
                key=(condition,parameter)
                result[key]=result.get(key,0)+value
            if remember:legacy.append(_inventory_progress_row(account,owner,operation,digest,0x5ff,deltas))
        if legacy:
            if callable(remember):remember(legacy)
            else:save_legacy_facts(db,legacy)
    if 30 in condition_types:result[(30,0)]=count
    return result


def _inventory_progress(db,account,condition_types,tables,remember,prime_legacy=False,receipt_preview=None,*,verified_rows=None):
    kinds=[kind for kind,conditions in INVENTORY_CONDITIONS.items()if conditions&condition_types]
    if not kinds:return {}
    has_facts='native_achievement_operations'in tables
    if has_facts and kinds==[0x5ff] and receipt_preview is not None:
        grouped=_grouped_enhancements(db,account,condition_types,remember,prime_legacy,receipt_preview)
        if grouped is not None:return grouped
    # Seek each current account owner through the existing (kind,owner)
    # index; otherwise SQLite can scan this kind across every account first.
    source=' FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid '
    args=[]
    if has_facts:
        # Bind the compact projection to its original receipt, actor, kind and
        # request hash. Covered rows never bring full bag JSON into Python.
        sql=('SELECT a.operation_id,a.owner,a.kind,a.request_hash,f.result_json,b.before_json,b.after_json'+source+
             'LEFT JOIN native_achievement_operations f ON f.operation=?||\':\'||o.account_id||\':\'||a.operation_id '
             'AND f.account_id=o.account_id AND f.owner=a.owner AND f.kind=?||\':\'||a.kind AND f.digest=a.request_hash '
             +_LEGACY_RECEIPT_JOIN)
        args.extend((INVENTORY_PROGRESS,INVENTORY_PROGRESS))
    else:sql='SELECT a.operation_id,a.owner,a.kind,a.request_hash,NULL,a.before_json,a.after_json'+source
    sql+='WHERE o.account_id=? AND '+_COVERED_RECEIPT_KINDS+' AND a.kind IN('+','.join('?'for _ in kinds)+')'
    args.extend((account,*kinds));result={};legacy=[]
    count_enhancements=0x5ff in kinds and 30 in condition_types
    enhancement_count=0
    receipts=_LegacyReceipts(db,account,prime_legacy,'achievement_inventory_receipt',receipt_preview)
    rows = verified_rows if verified_rows is not None else (_receipt_rows_with_facts(db, account, kinds) if has_facts and db.in_transaction
            else _receipt_rows(db, sql, args, 'achievement_inventory_receipt_read'))
    for operation,owner,kind,digest,raw,before,after in rows:
        if count_enhancements and kind==0x5ff:enhancement_count+=1
        if raw is None:
            deltas=receipts.project(kind,owner,operation,digest,before,after)
            if remember:legacy.append(_inventory_progress_row(account,owner,operation,digest,kind,deltas))
        elif kind==0x5ff and receipt_preview is not None:
            deltas=receipt_preview.decode_enhancement(raw)
        else:deltas=json.loads(raw)
        for condition,parameter,value in deltas:
            key=(condition,parameter);result[key]=result.get(key,0)+value
    if count_enhancements:result[(30,0)]=enhancement_count
    if legacy:
        if callable(remember):remember(legacy)
        else:save_legacy_facts(db,legacy)
    return result


SOCKET_SPEND='magic-stone-spend'
_RECEIPT_FACT_KINDS_SQL=', '.join(repr(kind) for kind in (
    SOCKET_SPEND, *(f'{INVENTORY_PROGRESS}:{receipt}' for receipt in INVENTORY_CONDITIONS)))
_SPEND_INSERT='INSERT INTO native_achievement_operations VALUES(?,?,?,?,?,?)'


def save_legacy_facts(db,rows):
    if rows:
        from els_server.storage import achievements as state
        if not db.in_transaction:raise ValueError('Legacy achievement facts require the original writer')
        if not state.exists(db):state.ensure(db)
        db.executemany(_SPEND_INSERT,rows)


def _socket_spend_row(account,owner,operation,quantity):
    value=str(quantity)
    return (f'{SOCKET_SPEND}:{account}:{operation}',account,owner,SOCKET_SPEND,
            hashlib.sha256(value.encode()).hexdigest(),value)


def record_socket_spend(db,account,owner,operation,quantity):
    """Record the count in the same transaction as its authenticated 1C4 receipt."""
    from els_server.storage import achievements as state
    if not state.exists(db):state.ensure(db)
    db.execute(_SPEND_INSERT,_socket_spend_row(account,owner,operation,quantity))


def _socket_units(db,account,tables,remember,prime_legacy=False,receipt_preview=None,*,verified_rows=None):
    has_facts='native_achievement_operations' in tables
    source=(' FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid '
            'WHERE o.account_id=? AND a.kind=452')
    if has_facts:
        # Join the original receipt and its current owner before trusting the
        # compact count. CASE skips the large historical JSON for covered rows.
        sql=("SELECT a.operation_id,a.owner,a.request_hash,json_extract(f.result_json,'$'), "
            'b.before_json,b.after_json FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid '
            "LEFT JOIN native_achievement_operations f ON f.operation=?||':'||o.account_id||':'||a.operation_id "
            'AND f.kind=? AND f.account_id=o.account_id AND f.owner=a.owner '
            +_LEGACY_RECEIPT_JOIN+'WHERE o.account_id=? AND a.kind=452 AND '+_COVERED_RECEIPT_KINDS)
        args=(SOCKET_SPEND,SOCKET_SPEND,account)
    else:
        sql='SELECT a.operation_id,a.owner,a.request_hash,NULL,a.before_json,a.after_json'+source
        args=(account,)
    total=0;legacy=[]
    receipts=_LegacyReceipts(db,account,prime_legacy,'achievement_socket_receipt',receipt_preview)
    rows = verified_rows if verified_rows is not None else (_receipt_rows_with_facts(db, account, (0x1c4,), socket=True) if has_facts and db.in_transaction
            else _receipt_rows(db, sql, args, 'achievement_socket_receipt_read'))
    for operation,owner,digest,quantity,before,after in rows:
        if before is not None:
            quantity=receipts.project(0x1c4,owner,operation,digest,before,after)
            if remember:legacy.append(_socket_spend_row(account,owner,operation,quantity))
        total+=quantity
    if legacy:
        if callable(remember):remember(legacy)
        else:save_legacy_facts(db,legacy)
    return total


def _expedition_join_level(payload,account,owner,stamp):
    # Existing ABD: result, fixed stage vector, own participation vector.
    # Only read this original prefix; ranking/name content is not a progress
    # input. Current native2C3C410 and guild_expedition.snapshot share it.
    code,stages=struct.unpack_from('>iI',payload)
    if code or stages!=12:raise ValueError('Committed expedition signup snapshot')
    offset=8+stages*struct.calcsize('>bibQQQQiQQ??')
    count=struct.unpack_from('>I',payload,offset)[0];offset+=4
    player=struct.Struct('>bQQbbQQiQQH');level=0
    for _ in range(count):
        stage,actor_account,actor,_,_,joined,*rest=player.unpack_from(payload,offset)
        offset+=player.size
        length=struct.unpack_from('>I',payload,offset)[0]
        offset+=4+length+struct.calcsize('>i?i')
        if offset>len(payload):raise ValueError('Truncated committed expedition member')
        if (actor_account,actor,joined)==(account,owner,stamp):level=max(level,stage)
    if not level:raise ValueError('Committed signup has no matching own participation')
    return level


def _remember_history(db, remember, legacy):
    if callable(remember):
        remember(legacy)
    elif remember:
        save_legacy_facts(db,legacy)



def _complete_account_receipt_groups(db, account, kinds, receipt_scope):
    # Visit each compact fact kind in result order. The startup covering
    # index handles grouping directly while every fact still seeks its receipt.
    labels={kind:SOCKET_SPEND if kind==0x1c4 else f'{INVENTORY_PROGRESS}:{kind}' for kind in kinds}
    marks=','.join('?' for _ in kinds)
    amount=db.execute('SELECT COUNT(*) FROM native_achievement_operations WHERE account_id=? AND kind IN ('
                      +marks+')',(account,*labels.values())).fetchone()[0]
    if amount<512:
        return None
    expected=dict(db.execute('SELECT a.kind,COUNT(*)'+receipt_scope+' GROUP BY a.kind',(account,*kinds)))
    if sum(expected.values())!=amount:
        # Partial and legacy accounts still load exactly their missing snapshots.
        return None
    sql=('SELECT f.result_json,COUNT(*) FROM native_achievement_operations f '
         'CROSS JOIN inventory_action_receipts a ON a.kind=? AND a.owner=f.owner '
         'AND a.operation_id=substr(f.operation,length(?)+1) AND f.operation=?||a.operation_id '
         'AND (a.kind=452 OR f.digest=a.request_hash) '
         'CROSS JOIN character_owners o ON o.uid=a.owner AND o.account_id=f.account_id '
         'WHERE f.account_id=? AND f.kind=? AND f.kind IN ('+_RECEIPT_FACT_KINDS_SQL+') AND '
         +_COVERED_RECEIPT_KINDS+' GROUP BY f.result_json')
    groups=[]
    with clock_stage('achievement_account_fact_groups'):
        for kind, receipt_count in sorted(expected.items()):
            prefix=f'{SOCKET_SPEND if kind==0x1c4 else INVENTORY_PROGRESS}:{account}:'
            rows=db.execute(sql,(kind,prefix,prefix,account,labels[kind])).fetchall()
            # The joined facts must cover every original receipt of this kind.
            if sum(count for _,count in rows)!=receipt_count:
                return None
            groups.extend((kind,raw,0,count) for raw,count in rows)
    return groups


def _grouped_receipt_history(db, account, condition_types, remember, prime_legacy, preview):
    # Bind every fact to its authoritative receipt in the caller's snapshot.
    # Only unmatched legacy rows need to bring both inventories into Python.
    kinds = [kind for kind, conditions in INVENTORY_CONDITIONS.items() if conditions & condition_types]
    if 45 in condition_types:
        kinds.append(0x1c4)
    if len(kinds) < 2:
        return None
    relation = (" FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid"
             " LEFT JOIN native_achievement_operations f"
             " ON f.operation=(CASE WHEN a.kind=452 THEN 'magic-stone-spend' ELSE 'inventory-progress' END)"
             "||':'||o.account_id||':'||a.operation_id AND f.account_id=o.account_id AND f.owner=a.owner"
             " AND f.kind=(CASE WHEN a.kind=452 THEN 'magic-stone-spend' ELSE 'inventory-progress:'||a.kind END)"
             " AND (a.kind=452 OR f.digest=a.request_hash)")
    where = " WHERE o.account_id=? AND " + _COVERED_RECEIPT_KINDS
    scope = relation + where + " AND a.kind IN (" + ','.join('?' for _ in kinds) + ")"
    args = (account, *kinds)
    result = {}
    missing = set()
    enhancement_count = socket_count = 0
    with clock_stage('achievement_receipt_groups'):
        receipt_scope=(' FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid'
                       +where+' AND a.kind IN ('+', '.join('?' for _ in kinds)+')')
        groups=_complete_account_receipt_groups(db,account,kinds,receipt_scope)
        if groups is None:
            groups = db.execute('SELECT a.kind,f.result_json,f.operation IS NULL,COUNT(*)' + scope +
                                ' GROUP BY a.kind,f.result_json,f.operation IS NULL', args)
        for kind, raw, unmatched, count in groups:
            if kind == 0x5ff:
                enhancement_count += count
            if unmatched:
                missing.add(kind)
            elif raw is None:
                return None
            elif kind == 0x1c4:
                quantity = _socket_fact_value(db, raw)
                if type(quantity) is not int:
                    return None
                socket_count += quantity * count
            else:
                try:
                    deltas = json.loads(raw)
                except (TypeError, ValueError):
                    return None
                if not isinstance(deltas,list) or any(type(delta) is not list or len(delta)!=3
                        or any(type(value) is not int for value in delta)
                        or delta[0] not in INVENTORY_CONDITIONS[kind] for delta in deltas):
                    return None
                for condition, parameter, quantity in deltas:
                    key = condition, parameter
                    result[key] = result.get(key, 0) + count * quantity
    if missing:
        # Legacy fact insertion keeps the original inventory-then-socket order.
        for socket in (False, True):
            subset = tuple(kind for kind in kinds if kind in missing and (kind == 0x1c4) == socket)
            if not subset:
                continue
            stage = 'achievement_socket_receipt' if socket else 'achievement_inventory_receipt'
            reader = _LegacyReceipts(db, account, prime_legacy, stage, preview)
            query = ('SELECT a.operation_id,a.owner,a.kind,a.request_hash,b.before_json,b.after_json' +
                     relation + ' JOIN inventory_action_receipts b ON b.rowid=a.rowid' + where +
                     ' AND f.operation IS NULL AND a.kind IN (' + ','.join('?' for _ in subset) + ')')
            legacy = []
            for operation,owner,kind,digest,before,after in _receipt_rows(db, query, (account,*subset), stage+'_read'):
                value = reader.project(kind,owner,operation,digest,before,after)
                if socket:
                    socket_count += value
                    if remember:legacy.append(_socket_spend_row(account,owner,operation,value))
                else:
                    for condition,parameter,quantity in value:
                        key = condition, parameter
                        result[key] = result.get(key,0) + quantity
                    if remember:legacy.append(_inventory_progress_row(account,owner,operation,digest,kind,value))
            if legacy:_remember_history(db, remember, legacy)
    if 45 in condition_types:
        result[(45,0)] = socket_count
    if 30 in condition_types and 0x5ff in kinds:
        result[(30,0)] = enhancement_count
    return result


def _arrival_receipt_inputs(db, account, kinds):
    # Match each compact fact to its authoritative account, owner, kind and
    # operation. Inventory facts also bind the request hash. For every legacy
    # row without a matching fact include both original snapshots exactly.
    # No ordering is required for equality: a changed sequence also reloads.
    query = (
        "SELECT a.operation_id,a.owner,a.kind,a.request_hash,"
        "f.result_json,"
        "b.before_json,b.after_json "
        "FROM character_owners o CROSS JOIN inventory_action_receipts a ON a.owner=o.uid "
        "LEFT JOIN native_achievement_operations f "
        "ON f.operation=(CASE WHEN a.kind=452 THEN 'magic-stone-spend' ELSE 'inventory-progress' END)"
        "||':'||o.account_id||':'||a.operation_id "
        "AND f.account_id=o.account_id AND f.owner=a.owner "
        "AND f.kind=(CASE WHEN a.kind=452 THEN 'magic-stone-spend' ELSE 'inventory-progress:'||a.kind END) "
        "AND (a.kind=452 OR f.digest=a.request_hash) " + _LEGACY_RECEIPT_JOIN
        + 'WHERE o.account_id=? AND ' + _COVERED_RECEIPT_KINDS +
        ' AND a.kind IN (' + ','.join('?' for _ in kinds) + ')')
    # Large or partially migrated histories retain the regular streaming
    # path once the request's existing preview budget would be exceeded.
    remaining = 8 * 1024 * 1024
    inputs = []
    with clock_stage('achievement_receipt_history_inputs'):
        for row in db.execute(query,(account,*kinds)):
            remaining -= getsizeof(row) + sum(getsizeof(value) for value in row)
            if remaining < 0:
                return None
            inputs.append(row)
    return inputs


@lru_cache(maxsize=64)
def _achievement_consumable_templates(groups):
    from els_server.domain.consumables import catalog
    return tuple(template for template,row in catalog().items() if row['cooldown_group'] in groups)


def _dungeon_filter(column,targets):
    if targets is None:
        return '',()
    marks=','.join('?' for _ in targets)
    return f' AND {column} IN ({marks}) ',targets


def counts(db,account,condition_types,*,remember_socket=False,prime_legacy=False,receipt_preview=None,consumable_groups=None,
           dungeon_targets=None):
    if not condition_types&{2,4,5,7,10,16,18,19,23,24,25,26,27,28,29,30,32,34,35,36,43,44,45,49,51,52,53,56,57,58,59,60,61,62,63,66}:return {}
    tables=present(db);result={}
    cached_history=None
    if 'inventory_action_receipts'in tables:
        if receipt_preview is not None and db.in_transaction and 'native_achievement_operations' in tables:
            cached_history=_grouped_receipt_history(db,account,condition_types,remember_socket,prime_legacy,receipt_preview)
        if cached_history is None and receipt_preview is not None and receipt_preview.reuse_history and db.in_transaction:
            cached_history=receipt_preview.read_history(db,account,condition_types,tables,remember_socket,prime_legacy)
        if cached_history is None:
            with clock_stage('achievement_inventory_receipts'):
                result.update(_inventory_progress(db,account,condition_types,tables,remember_socket,prime_legacy,receipt_preview))
        else:
            result.update(cached_history)
        if 16 in condition_types:result.setdefault((16,189800),0)
        if 60 in condition_types:result.setdefault((60,0),0)
    if 66 in condition_types and 'native_achievement_operations'in tables:
        for raw, in db.execute("SELECT result_json FROM native_achievement_operations WHERE account_id=?AND kind='noah-note'",(account,)):
            result[(66,json.loads(raw)['npc'])]=1
    if 'native_achievement_operations' in tables:
        counters={name:key for name,key in (('guild-banner',(59,0)),('play-day',(10,0)),
                  ('spa-buff',(7,964)),('duel-invite',(29,0))) if key[0] in condition_types}
        if counters:
            placeholders=','.join('?' for _ in counters)
            saved=dict(db.execute('SELECT kind,COUNT(*) FROM native_achievement_operations '
                'WHERE account_id=? AND kind IN ('+placeholders+') GROUP BY kind',(account,*counters)))
            result.update((key,saved.get(name,0)) for name,key in counters.items())
    if 30 in condition_types and 32 not in condition_types and 'inventory_action_receipts'in tables:
        # Approved interpretation of bonus-check0: every committed paid
        # ordinary/smith5FF settlement, including failure; no219amulet jump.
        result[(30,0)]=db.execute('SELECT COUNT(*)FROM character_owners o '
            'CROSS JOIN inventory_action_receipts a ON a.owner=o.uid WHERE o.account_id=? AND a.kind=?',(account,0x5ff)).fetchone()[0]
    if 49 in condition_types and 'reward_receipts'in tables:
        # Only final clears persist dungeon_clear in this immutable run UUID
        # receipt. Loading, stage fragments, failures and kills do not.
        # Unary + removes the UID column affinity so SQLite can seek the
        # JSON expression index for each account-owned character.
        column="json_extract(a.grant_json,'$.dungeon_clear[0]')"
        filter_sql,filter_ids=_dungeon_filter(column,None if dungeon_targets is None else dungeon_targets[49])
        with clock_stage('achievement_dungeon_clear_history'):
            for dungeon,count in db.execute(f"SELECT {column},COUNT(*) "
                    "FROM reward_receipts a WHERE COALESCE(json_extract(a.grant_json,'$.owner'),1001)IN "
                    "(SELECT +uid FROM character_owners WHERE account_id=?) "
                    "AND json_type(a.grant_json,'$.dungeon_clear')='array' "
                    f"{filter_sql} GROUP BY {column}",(account,*filter_ids)):
                result[(49,dungeon)]=count
    if 2 in condition_types and 'dungeon_records'in tables:
        # The reward writer keeps only positive server-measured best times.
        # Loading, failed runs and old unmeasured zero-time receipts do not
        # create these rows. One account may attain its best on another role.
        filter_sql,filter_ids=_dungeon_filter('d.map_id',None if dungeon_targets is None else dungeon_targets[2])
        with clock_stage('achievement_dungeon_best_history'):
            for dungeon,seconds in db.execute('SELECT d.map_id,MIN(d.seconds) FROM character_owners o '
                    'CROSS JOIN dungeon_records d ON d.uid=o.uid WHERE o.account_id=? '
                    f'{filter_sql} GROUP BY d.map_id',(account,*filter_ids)):
                result[(2,dungeon)]=seconds
    if condition_types&{4,5}and 'official_pvp_profiles'in tables:
        from els_server.domain.pvp_official_1v1_policy import POLICY,CHANNEL_CLASS
        # These cumulative counters are changed by the sealed official
        # settlement writer. AP spending/registration preserve them; draws
        # and the leaver's penalty do not become defeats. Unknown historical
        # profiles and practice/duel records are not adopted into this policy.
        wins,losses=db.execute("SELECT COALESCE(SUM(json_extract(profile_json,'$.wins')),0),"
            "COALESCE(SUM(json_extract(profile_json,'$.losses')),0)FROM official_pvp_profiles "
            "WHERE account_id=?AND policy=?",(account,POLICY)).fetchone()
        if 4 in condition_types:result[(4,CHANNEL_CLASS)]=wins
        if 5 in condition_types:result[(5,CHANNEL_CLASS)]=losses
    if 'native_couple_pairs_v1'in tables:
        # One immutable generation is created only after mutual acceptance.
        # It belongs to both accounts and survives farewell or remarriage.
        if 18 in condition_types:
            result[(18,0)]=db.execute('SELECT COUNT(*)FROM native_couple_pairs_v1 p '
                'WHERE (a_account=? OR b_account=?) AND '+_couple_only(),(account,account)).fetchone()[0]
        if 19 in condition_types and {'native_wedding_bookings','native_wedding_ceremonies'}<=tables:
            # The revamp requires an actual ceremony, including a reminder
            # ceremony. A reservation or deadline marriage is not a wedding;
            # guest attendance is not either spouse holding that ceremony.
            result[(19,0)]=db.execute("SELECT COUNT(*)FROM native_wedding_ceremonies c "
                "JOIN native_wedding_bookings b ON b.id=c.reservation AND b.pair_id=c.pair_id "
                "JOIN native_couple_pairs_v1 p ON p.id=c.pair_id "
                "WHERE c.mode='ceremony'AND b.finished_at=c.at AND b.canceled_at IS NULL "
                "AND json_extract(b.ring_json,'$.template') IN (277141,277142) "
                "AND(p.a_account=?OR p.b_account=?)",(account,account)).fetchone()[0]
    if 'inventory_action_receipts'in tables:
        # The1C4 writer debits only socket stones. The6E7 writer also journals
        # applying its pending result, which debits zero stones; counting RPCs
        # would award that same paid magic-stone use twice.
        if 45 in condition_types and cached_history is None:
            with clock_stage('achievement_socket_receipts'):
                result[(45,0)]=_socket_units(db,account,tables,remember_socket,prime_legacy,receipt_preview)
        # These are the actual special profession tools. Ordinary crafting
        # and the flask9AE gauge-reward claim are separate operations.
        for condition,kind in((51,0x705),(52,0x707)):
            if condition in condition_types:
                result[(condition,0)]=db.execute('SELECT COUNT(*)FROM character_owners o '
                    'CROSS JOIN inventory_action_receipts a ON a.owner=o.uid WHERE o.account_id=? AND a.kind=?',
                    (account,kind)).fetchone()[0]
    if 53 in condition_types and 'profession_anvil_receipts'in tables:
        result[(53,0)]=db.execute('SELECT COUNT(*)FROM profession_anvil_receipts WHERE account_id=?',(account,)).fetchone()[0]
    if 35 in condition_types and 'consumable_uses'in tables:
        from els_server.domain.consumables import catalog
        # Native 35 uses COOLTIME_ITEM_GROUP. The receipt retains the actual
        # template even when the native pet cooldown uses a representative.
        templates=None if consumable_groups is None else _achievement_consumable_templates(consumable_groups)
        predicate='' if templates is None else ' AND a.template IN ('+','.join('?' for _ in templates)+')'
        parameters=(account,*templates) if templates is not None else (account,)
        if templates is None or templates:
            # The existing index orders (owner, template). Sum the grouped
            # owner counts into the same account cooldown totals.
            with clock_stage('achievement_consumable_history'):
                rows=db.execute('SELECT a.template,COUNT(*) FROM character_owners o '
                    'CROSS JOIN consumable_uses a ON a.owner=o.uid WHERE o.account_id=?'+predicate+
                    ' GROUP BY o.uid,a.template',parameters)
                definitions=catalog()
                for template,count in rows:
                    group=definitions[template]['cooldown_group']
                    result[(35,group)]=result.get((35,group),0)+count
    if 36 in condition_types and 'known_resurrection_spends'in tables:
        # The existing writer spends one owned stone per committed current
        # life. Opening a box, free revival and repeated life/operation cannot
        # contribute to this counter.
        result[(36,0)]=db.execute('SELECT COUNT(*)FROM known_resurrection_spends a '
            'JOIN character_owners o ON o.uid=a.owner WHERE o.account_id=?',(account,)).fetchone()[0]
    if 23 in condition_types and 'native_guild_operations_v2'in tables:
        # The committed291 ACK is i32(success),bool(kicked),u64(target).
        # Match an ordinary self-departure; an officer's expulsion is not
        # the officer leaving, and the expelled target did not request it.
        result[(23,0)]=db.execute("SELECT COUNT(*)FROM native_guild_operations_v2 a JOIN character_owners o ON o.uid=a.owner "
            "WHERE o.account_id=?AND a.kind=?AND json_extract(a.result,'$.events[0][0]')=? "
            "AND json_extract(a.result,'$.events[0][1]')=printf('0000000000%016llx',a.owner)",
            (account,0x290,0x291)).fetchone()[0]
    if 56 in condition_types and 'native_guild_operations_v2'in tables:
        # Each successful803 harvest consumes one owned plot, independently
        # of how many crop items its native recipe produces. Plant, remove,
        # water and failed/immature harvests are different operations.
        result[(56,0)]=db.execute("SELECT COUNT(*)FROM native_guild_operations_v2 a JOIN character_owners o ON o.uid=a.owner "
            "WHERE o.account_id=?AND a.kind=?AND json_extract(a.result,'$.events[0][0]')=? "
            "AND substr(json_extract(a.result,'$.events[0][1]'),1,8)='00000000'",
            (account,0x803,0x804)).fetchone()[0]
    if condition_types&{57,58}and 'native_guild_operations_v2'in tables:
        # The2022revamp changed CLEAR-named enums to participation. Each
        # successful ABC is already one immutable own command operation;
        # guild-wide AC1 clears and later AC0 claims are different sources.
        rows=db.execute("SELECT a.owner,a.created_at,json_extract(a.result,'$.events[0][1]')"
            "FROM native_guild_operations_v2 a JOIN character_owners o ON o.uid=a.owner "
            "WHERE o.account_id=?AND a.kind=?AND json_extract(a.result,'$.events[0][0]')=? "
            "AND substr(json_extract(a.result,'$.events[0][1]'),1,8)='00000000'",
            (account,0xabc,0xabd))
        level=total=0
        for owner,stamp,payload in rows:
            total+=1
            if 57 in condition_types:
                level=max(level,_expedition_join_level(bytes.fromhex(payload),account,owner,stamp))
        if 57 in condition_types:result[(57,0)]=level
        if 58 in condition_types:result[(58,0)]=total
    if 24 in condition_types and 'native_guild_actions'in tables:
        result[(24,0)]=db.execute('SELECT COUNT(*)FROM native_guild_actions a JOIN character_owners o ON o.uid=a.owner '
            'WHERE o.account_id=?AND a.kind=?',(account,0x6c8)).fetchone()[0]
    if 25 in condition_types and 'native_guild_quest_facts_v2'in tables:
        # Activity100 is the producer's actually credited honor after caps;
        # history survives guild departure and weekly task rollover.
        result[(25,0)]=db.execute("SELECT COALESCE(SUM(json_extract(f.value,'$[1]')),0) "
            "FROM native_guild_quest_facts_v2 a JOIN character_owners o ON o.uid=a.owner "
            "JOIN json_each(a.facts_json,'$.activities')f WHERE o.account_id=?AND json_extract(f.value,'$[0]')=100",
            (account,)).fetchone()[0]
    if 26 in condition_types and 'native_guild_operations_v2'in tables:
        # Board posts have their own successful27D/27E receipt. Editing the
        # announcement/greeting, deleting posts and failed daily-limit calls
        # do not count; the retained receipt survives later post deletion.
        result[(26,0)]=db.execute("SELECT COUNT(*)FROM native_guild_operations_v2 a JOIN character_owners o ON o.uid=a.owner "
            "WHERE o.account_id=?AND a.kind=?AND json_extract(a.result,'$.events[0][0]')=? "
            "AND substr(json_extract(a.result,'$.events[0][1]'),1,8)='00000000'",
            (account,0x27d,0x27e)).fetchone()[0]
    if 27 in condition_types and 'native_player_trades'in tables:
        # perform() seals exactly two different accounts. One trade counts
        # once for each participant, independent of its two inventory receipts.
        result[(27,0)]=db.execute("SELECT COUNT(*)FROM native_player_trades WHERE "
            "json_extract(ledger_json,'$[0].account')=?OR json_extract(ledger_json,'$[1].account')=?",(account,account)).fetchone()[0]
    if 28 in condition_types and 'player_mail_receipts'in tables:
        result[(28,0)]=db.execute('SELECT COUNT(*)FROM player_mail_receipts WHERE account_id=?',(account,)).fetchone()[0]
    if condition_types&{43,44}and 'resonance2026_reset_receipts'in tables:
        from els_server.domain.resonance_2026_reset_items import reset_items
        from els_server.domain.resonance_category_scroll import scroll_items
        # One coin per refunded point, one scroll per category reset. Reuse
        # the owned-item families accepted by the existing debit operations.
        for kind,load_items,item_kind in((43,reset_items,'coin'),(44,scroll_items,'scroll')):
            if kind not in condition_types:continue
            templates=load_items().allowed[item_kind]
            result[(kind,0)]=db.execute("SELECT COALESCE(SUM(json_extract(c.value,'$.quantity')),0) "
                "FROM resonance2026_reset_receipts a JOIN json_each(a.consumed_json)c "
                "WHERE a.account=?AND json_extract(c.value,'$.template')IN("+','.join('?'for _ in templates)+')',
                (account,*templates)).fetchone()[0]
    if condition_types&{61,62}and 'fishing_attempts'in tables:
        # Each settled attempt, including a miss, is one61. Only the actual
        # committed caught item contributes to62, never a bait debit or retry.
        groups=list(db.execute('SELECT caught,fish,COUNT(*)FROM fishing_attempts WHERE account=?GROUP BY caught,fish',(account,)))
        if 61 in condition_types:result[(61,0)]=sum(n for _,_,n in groups)
        if 62 in condition_types:
            result.update({(62,fish):n for caught,fish,n in groups if caught and fish is not None})
    if 63 in condition_types and 'pet_expedition_receipts'in tables:
        result[(63,0)]=db.execute("SELECT COUNT(*)FROM pet_expedition_receipts WHERE account=?AND action='complete'",(account,)).fetchone()[0]
    return result
