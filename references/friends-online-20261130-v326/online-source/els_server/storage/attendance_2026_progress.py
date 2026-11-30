"""Account-scoped progress ledger for selected 518; no stamps or grants yet.

The session supplies authoritative period boundaries and server-observed facts.
This layer deliberately cannot select a reset time, mutate ED, mint mail, mark
reward bits or open an event. Missing reward maps remain unresolved. It can be
integrated with the final task/mail transaction after those rules are recovered.
"""
import contextlib
import hashlib
import json
import sqlite3
import time
from functools import lru_cache
from pathlib import Path
from els_server.performance import clock_stage
from els_server.storage.attendance_fact_codec import decoded_row, digest_text, encode_payload, operation_key, read_fact
from els_server.storage.sqlite_timing import begin_write,commit_write,end_write


_CLOSED_CAMPAIGN = 'combined-518'
_CLOSED_DEFINITION = 'cd4affa146f5f515b2cf7b883632eea18fd221a261f86884c8a4aa181cb36431'
_CLOSED_PERIODS = '016edb10c51db08ca9b67366c90487d6956078c003b2d6379fb06cb3ba3c4509'
_CLOSED_END = 1796004000
_CLOSED_MAIL_END = 1796090400
_ARCHIVE_FORMAT = 'els-closed-attendance518-facts-v1'


def _archive_identity(path):
    state = path.stat()
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


@lru_cache(maxsize=8)
def _archive_hash(path, identity, expected):
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected or _archive_identity(path) != identity:
        raise ValueError('Closed attendance archive file identity changed')


@contextlib.contextmanager
def _open_fact_archive(binding):
    path = Path(binding['file'])
    if not path.is_absolute() or not path.is_file() or path.resolve(strict=True) != path:
        raise ValueError('Closed attendance archive path unavailable')
    identity = _archive_identity(path)
    _archive_hash(path, identity, binding['file_sha256'])
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as archive:
        row = archive.execute('SELECT receipt_json FROM archive_receipt WHERE id=1').fetchone()
        if row is None or json.loads(row[0]) != binding['receipt'] or _archive_identity(path) != identity:
            raise ValueError('Closed attendance archive receipt changed')
        yield archive
        if _archive_identity(path) != identity:
            raise ValueError('Closed attendance archive changed during read')


def _fact_archive(db, campaign, definition):
    exists = db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='activity518_fact_archive' AND type='table'").fetchone()
    if exists is None:
        return None
    row = db.execute('SELECT binding FROM main.activity518_fact_archive WHERE campaign=?', (campaign,)).fetchone()
    if row is None:
        return None
    if campaign != _CLOSED_CAMPAIGN or definition != _CLOSED_DEFINITION or time.time() < _CLOSED_END:
        raise ValueError('Closed attendance archive deadline or definition mismatch')
    binding = json.loads(row[0])
    receipt = binding['receipt']
    if (receipt['format'], receipt['campaign'], receipt['definition'], receipt['periods'], receipt['end'],
            receipt['mail_end']) != (_ARCHIVE_FORMAT, _CLOSED_CAMPAIGN, _CLOSED_DEFINITION, _CLOSED_PERIODS,
                                    _CLOSED_END, _CLOSED_MAIL_END):
        raise ValueError('Closed attendance archive binding mismatch')
    highwater = binding['highwater']
    if type(highwater) is not int or type(receipt['last_rowid']) is not int or not 0 < receipt['last_rowid'] <= highwater:
        raise ValueError('Closed attendance archive rowid bound')
    anchor = db.execute('SELECT campaign,account,operation,period,payload,payload_sha256 '
                        'FROM main.activity518_facts WHERE rowid=?', (highwater,)).fetchone()
    decoded = decoded_row((highwater, *anchor))[1:] if anchor is not None else None
    if decoded is None or hashlib.sha256(json.dumps(decoded,ensure_ascii=True,separators=(',',':')).encode('ascii')).hexdigest()!=binding['anchor_sha256']:
        raise ValueError('Closed attendance archive rowid anchor changed')
    return binding


_OPERATION_RECEIPT = ('SELECT payload_sha256 FROM activity518_facts '
                      'WHERE campaign=? AND account=? AND operation IN (?,?)')


def _key(value):
    if type(value) is not str or not value or len(value) > 160:
        raise ValueError('Invalid progress identity')
    return value


def _number(value):
    if type(value) is not int or not 0 <= value < (1 << 63):
        raise ValueError('Invalid authoritative progress number')
    return value


class AttendanceProgress:
    def __init__(self, connection, definition, *, campaign_id, definition_sha256):
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError('A caller-owned SQLite connection is required')
        self.db = connection
        self.definition = definition
        self.campaign = _key(campaign_id)
        if (type(definition_sha256) is not str or len(definition_sha256) != 64
                or any(c not in '0123456789abcdef' for c in definition_sha256)):
            raise ValueError('Original definition SHA256 is required')
        self.digest = definition_sha256

    @contextlib.contextmanager
    def _transaction(self):
        if self.db.in_transaction:
            raise RuntimeError('Progress transaction cannot commit another operation')
        with clock_stage('attendance_begin'):
            acquired=begin_write(self.db)
        failed=True
        try:
            with clock_stage('attendance_write'):
                yield
            with clock_stage('attendance_commit'):
                commit_write(self.db)
            failed=False
        except BaseException:
            self.db.rollback()
            raise
        finally:end_write(acquired,failed=failed)

    def initialize(self):
        # Startup verifies the immutable file before taking the shared SQLite writer.
        if self.campaign == _CLOSED_CAMPAIGN:
            binding = _fact_archive(self.db, self.campaign, self.digest)
            if binding is not None:
                with _open_fact_archive(binding):
                    pass
        with self._transaction():
            for sql in (
                '''CREATE TABLE IF NOT EXISTS activity518_campaigns(
                    campaign TEXT PRIMARY KEY, definition_sha256 TEXT NOT NULL)''',
                '''CREATE TABLE IF NOT EXISTS activity518_periods(
                    campaign TEXT NOT NULL, period TEXT NOT NULL,
                    starts INTEGER NOT NULL, ends INTEGER NOT NULL,
                    PRIMARY KEY(campaign,period))''',
                '''CREATE TABLE IF NOT EXISTS activity518_facts(
                    campaign TEXT NOT NULL, account TEXT NOT NULL, operation TEXT NOT NULL,
                    period TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
                    PRIMARY KEY(campaign,account,operation))''',
                '''CREATE TABLE IF NOT EXISTS activity518_progress(
                    campaign TEXT NOT NULL, account TEXT NOT NULL, period TEXT NOT NULL,
                    dungeon_clears INTEGER NOT NULL, online_seconds INTEGER NOT NULL,
                    PRIMARY KEY(campaign,account,period))'''):
                self.db.execute(sql)
            old = self.db.execute('SELECT definition_sha256 FROM activity518_campaigns WHERE campaign=?', (self.campaign,)).fetchone()
            if old and old[0] != self.digest:
                raise ValueError('Campaign definition changed; preserve existing progress')
            self.db.execute('INSERT OR IGNORE INTO activity518_campaigns VALUES (?,?)', (self.campaign,self.digest))
            self.db.execute('CREATE INDEX IF NOT EXISTS activity518_facts_account_period ON activity518_facts(campaign,account,period)')
            # This prefix puts the implicit rowid next for carried-task cursors;
            # the period index has a day key between the account and that rowid.
            self.db.execute('CREATE INDEX IF NOT EXISTS activity518_facts_account_cursor ON activity518_facts(campaign,account)')
            self.db.execute("""CREATE INDEX IF NOT EXISTS activity518_facts_online_end
                ON activity518_facts(campaign,account,period,json_extract(payload,'$.ends'),json_extract(payload,'$.starts'))
                WHERE json_extract(payload,'$.kind')='online' AND json_extract(payload,'$.qualifies')=1""")

    def register_period(self, period, starts, ends):
        """Explicit caller-supplied period; no default reset hour or auto rollover."""
        _key(period);_number(starts);_number(ends)
        if starts >= ends:
            raise ValueError('Invalid period boundaries')
        with self._transaction():
            old = self.db.execute('SELECT starts,ends FROM activity518_periods WHERE campaign=? AND period=?', (self.campaign,period)).fetchone()
            if old and tuple(old) != (starts,ends):
                raise ValueError('Cannot change an existing progress period')
            overlap = self.db.execute('SELECT 1 FROM activity518_periods WHERE campaign=? AND period<>? AND starts<? AND ends>?', (self.campaign,period,ends,starts)).fetchone()
            if overlap:
                raise ValueError('Account progress periods must not overlap')
            self.db.execute('INSERT OR IGNORE INTO activity518_periods VALUES (?,?,?,?)', (self.campaign,period,starts,ends))

    def snapshot(self, account, period):
        _key(account);_key(period)
        row = self.db.execute('SELECT dungeon_clears,online_seconds FROM activity518_progress WHERE campaign=? AND account=? AND period=?', (self.campaign,account,period)).fetchone()
        clears,seconds = row if row else (0,0)
        return dict(dungeon_clears=clears,online_seconds=seconds,
                    counter_condition_met=(clears >= 5 or seconds >= 3600),
                    stamp_committed=False,reward_granted=False)

    def record_dungeon(self, *, account, period, operation, character, level,
                       occurred_at, dungeon_id, appropriate_level):
        _number(occurred_at);_number(dungeon_id)
        allowed = self.definition.counts_as_dungeon_clear(dungeon_id,appropriate_level=appropriate_level)
        return self._record(account,period,operation,character,level,
                            dict(kind='dungeon',occurred_at=occurred_at,dungeon_id=dungeon_id,
                                 appropriate_level=appropriate_level,qualifies=allowed))

    def record_dungeon_atomic(self, *, account, period, operation, character, level,
                              occurred_at, dungeon_id, appropriate_level):
        """Join an existing clear transaction; never commit or roll it back."""
        if not self.db.in_transaction:
            raise RuntimeError('Caller-owned clear transaction required')
        _number(occurred_at);_number(dungeon_id)
        allowed = self.definition.counts_as_dungeon_clear(dungeon_id, appropriate_level=appropriate_level)
        return self._record(account,period,operation,character,level,
                            dict(kind='dungeon',occurred_at=occurred_at,dungeon_id=dungeon_id,
                                 appropriate_level=appropriate_level,qualifies=allowed), join_transaction=True)

    def record_online(self, *, account, period, operation, character, level, starts, ends):
        _number(starts);_number(ends)
        if starts >= ends:
            raise ValueError('An observed online interval must have positive duration')
        return self._record(account,period,operation,character,level,
                            dict(kind='online',starts=starts,ends=ends,qualifies=True))

    def record_online_atomic(self, *, account, period, operation, character, level, starts, ends):
        """Join this selected actor's online pair; never commit its writer."""
        if not self.db.in_transaction:raise RuntimeError('Caller-owned online transaction required')
        _number(starts);_number(ends)
        if starts>=ends:raise ValueError('An observed online interval must have positive duration')
        return self._record(account,period,operation,character,level,
                            dict(kind='online',starts=starts,ends=ends,qualifies=True),join_transaction=True)

    def _archive(self):
        if self.campaign==_CLOSED_CAMPAIGN and (time.time()>=_CLOSED_END or _archive_hash.cache_info().currsize):
            return _fact_archive(self.db,self.campaign,self.digest)
        return None

    def fact_rows(self,account,floor,*,period=None):
        binding=self._archive()
        if period is None:
            fields='period,payload,payload_sha256';suffix='';args=(self.campaign,account,floor)
        else:
            fields='payload';suffix=' AND period=?';args=(self.campaign,account,floor,period)
        sql=f'SELECT {fields} FROM activity518_facts WHERE campaign=? AND account=? AND '
        if binding is None:
            yield from self.db.execute(sql+'rowid>?'+suffix,args)
        else:
            with _open_fact_archive(binding) as archive:
                yield from archive.execute(sql+'original_rowid>?'+suffix+' ORDER BY original_rowid',args)

    def fact_cursor(self,account,floor,binding):
        with _open_fact_archive(binding) as archive:
            return archive.execute('SELECT coalesce(max(original_rowid),0) FROM activity518_facts '
                                   'WHERE campaign=? AND account=? AND original_rowid>?',
                                   (self.campaign,account,floor)).fetchone()[0]

    def _record(self, account, period, operation, character, level, fact, *, join_transaction=False):
        _key(account);_key(period);_key(operation);_key(character);_number(level)
        fact.update(character=character,level=level,period=period)
        fact['qualifies'] = fact['qualifies'] and level >= self.definition.minimum_level
        payload = json.dumps(fact,sort_keys=True,separators=(',',':'))
        digest = hashlib.sha256(payload.encode()).hexdigest()
        use_compact = self.campaign == 'combined-518'
        compact_operation = operation_key(operation) if use_compact else operation
        with (contextlib.nullcontext() if join_transaction else self._transaction()):
            binding = self._archive()
            if binding is None:
                old = self.db.execute(_OPERATION_RECEIPT, (self.campaign, account, operation, compact_operation)).fetchall()
            else:
                with _open_fact_archive(binding) as archive:
                    old = archive.execute(_OPERATION_RECEIPT, (self.campaign, account, operation, compact_operation)).fetchall()
                if not old:
                    raise ValueError('Attendance fact campaign archived')
            if old:
                if len(old) != 1 or digest_text(old[0][0]) != digest:
                    raise ValueError('Operation identity reused for different facts')
                return self.snapshot(account,period)
            bounds = self.db.execute('SELECT starts,ends FROM activity518_periods WHERE campaign=? AND period=?', (self.campaign,period)).fetchone()
            if not bounds:
                raise ValueError('Authoritative period is not registered')
            if fact['kind'] == 'online':
                valid = bounds[0] <= fact['starts'] < fact['ends'] <= bounds[1]
            else:
                valid = bounds[0] <= fact['occurred_at'] < bounds[1]
            if not valid:
                raise ValueError('Fact crosses or falls outside the authoritative period')
            row=self.db.execute('SELECT dungeon_clears,online_seconds FROM activity518_progress WHERE campaign=? AND account=? AND period=?',(self.campaign,account,period)).fetchone()
            added=0
            if row is not None and fact['kind']=='online' and fact['qualifies'] and row[1]<3600:
                # Only intersecting, already committed spans can reduce this
                # fact's new seconds. Normal successive observations seek past
                # all prior ends in the index, irrespective of ledger length.
                start,end=fact['starts'],fact['ends']
                spans=self.db.execute("""SELECT json_extract(payload,'$.starts'),json_extract(payload,'$.ends')
                    FROM activity518_facts WHERE campaign=? AND account=? AND period=?
                    AND json_extract(payload,'$.kind')='online' AND json_extract(payload,'$.qualifies')=1
                    AND json_extract(payload,'$.ends')>? AND json_extract(payload,'$.starts')<?""",
                    (self.campaign,account,period,start,end))
                cursor=start;covered=0
                for begin,finish in sorted(spans):
                    begin=max(start,begin);finish=min(end,finish)
                    covered+=max(0,finish-max(begin,cursor));cursor=max(cursor,finish)
                added=end-start-covered
            if use_compact:
                payload, digest = encode_payload(period,payload,fact=fact),bytes.fromhex(digest)
            self.db.execute('INSERT INTO activity518_facts VALUES (?,?,?,?,?,?)',
                            (self.campaign,account,compact_operation,period,payload,digest))
            current=self.snapshot(account,period)
            # The inserted fact changes only its own counter. Once that counter
            # is capped, preserve the durable fact without decoding its history.
            if ((fact['kind']=='online' and current['online_seconds']>=3600)
                    or (fact['kind']=='dungeon' and current['dungeon_clears']>=5)):
                return current
            if row is None:
                # Older fact ledgers may have no derived counter yet. Rebuild
                # once; every normal writer maintains facts and counters in
                # this same transaction, including joined dungeon clears.
                facts = [read_fact(period,row[0]) for row in self.db.execute('SELECT payload FROM activity518_facts WHERE campaign=? AND account=? AND period=?', (self.campaign,account,period))]
                clears = min(5,sum(f['kind']=='dungeon' and f['qualifies'] for f in facts))
                spans = sorted((f['starts'],f['ends']) for f in facts if f['kind']=='online' and f['qualifies'])
                seconds = 0
                last_end = None
                for begin,end in spans:
                    seconds += max(0,end-max(begin,last_end if last_end is not None else begin))
                    last_end = max(end,last_end if last_end is not None else end)
            else:
                clears=min(5,row[0]+(fact['kind']=='dungeon' and fact['qualifies']))
                seconds=min(3600,row[1]+added)
            self.db.execute('INSERT INTO activity518_progress VALUES (?,?,?,?,?) ON CONFLICT(campaign,account,period) DO UPDATE SET dungeon_clears=excluded.dungeon_clears,online_seconds=excluded.online_seconds', (self.campaign,account,period,clears,min(3600,seconds)))
            return self.snapshot(account,period)
