"""Atomic quest state, progress evidence, inventory consumption and rewards."""
from contextlib import closing,contextmanager,nullcontext
from pathlib import Path
from els_server.storage.read_scope import canonical_path
from els_server.performance import clock_stage
import hashlib,json,sqlite3,struct,time,functools
from els_server.domain.seal_quests import quest_catalog,sequence,require_eligible,target,objective_increment,acceptance_available,skill_quest_hidden
from els_server.storage.character_schema import character_uid
from els_server.storage.inventory_state import load_items,grant_items
from els_server.storage import periodic_quest_scope as erp_scope
from els_server.domain.wedding_quests import contains as wedding_weekly
from els_server.storage.erp_support_quest_scope import _table_snapshot
from els_server.storage.attendance_archive_guards import has_unreviewed_trigger


SAVED_OBJECTIVE_KINDS=frozenset((3,31,38,70,80,81,110,121))
_PROGRESS_RECEIPT='SELECT proof_hash,event_json FROM quest_progress_events WHERE owner=? AND event_id=?'


def ordinary_action(qid, *, photo_scoped, skipping):
    from els_server.domain.mentor_quests import contains as mentor_contains
    from els_server.domain.guild_quests import contains as guild_contains
    return (not photo_scoped and not skipping and not erp_scope.scoped(qid)
            and qid not in (26770,35630,52700,54620) and qid not in range(169600,169605)
            and not wedding_weekly(qid) and not mentor_contains(qid) and not guild_contains(qid))


@functools.lru_cache(maxsize=1)
def collection_quest_ids():
    catalog=quest_catalog()
    return frozenset(q for q in catalog.quests if any(sub['m_eClearType'] in SAVED_OBJECTIVE_KINDS for sub in catalog.objectives(q)))


@contextmanager
def _progress_connection(path,transaction,*,connection=None):
    """Own one writer normally; a shared caller owns its exact active writer."""
    if transaction is None:
        with closing(sqlite3.connect(path,timeout=10)) if connection is None else nullcontext(connection) as db:
            with write_transaction(db):
                yield db
        return
    if not isinstance(transaction,sqlite3.Connection) or not transaction.in_transaction:
        raise ValueError('Quest shared progress requires an active transaction')
    attached=transaction.execute('PRAGMA database_list').fetchall()
    main=[row[2] for row in attached if row[1]=='main']
    if (len(main)!=1 or not main[0] or canonical_path(main[0])!=canonical_path(path)
            or any(row[1] not in ('main','temp') for row in attached)):
        raise ValueError('Quest shared progress database mismatch')
    yield transaction
    if not transaction.in_transaction:
        raise ValueError('Quest shared progress transaction ended')


def _has_triggers(db):
    return has_unreviewed_trigger(db, include_temp=True)


@contextmanager
def _action_connection(path,transaction,project):
    if project is None or transaction is not None:
        with clock_stage('quest_action_write'),_progress_connection(path,transaction) as db:
            yield db,None,False
        return
    with closing(sqlite3.connect(path,timeout=10)) as db:
        snapshot=None;replay=False
        with clock_stage('quest_action_snapshot'):
            try:
                db.execute('BEGIN')
                revision=db.execute('PRAGMA data_version').fetchone()[0]
                if db.execute('PRAGMA journal_mode').fetchone()[0]=='wal' and not _has_triggers(db):
                    snapshot,replay=project(db)
            except (ValueError,sqlite3.Error):
                # Defer a failed speculative read to the original guarded path.
                snapshot=None
        if replay:
            try:
                db.execute('PRAGMA query_only=ON')
                with clock_stage('quest_action_read_replay'):
                    yield db,snapshot,True
            finally:
                db.rollback()
            return
        db.rollback()
        with clock_stage('quest_action_write'),_progress_connection(path,None,connection=db):
            if snapshot is not None and db.execute('PRAGMA data_version').fetchone()[0]!=revision:
                snapshot=None
            yield db,snapshot,False


_EVENT_OBJECTIVES = {
    'kill': (2,4,27,71), 'clear': (6,8,27,32,71), 'stage_clear': (27,71),
    'visit_town': (24,27,71), 'visit_dungeon': (26,27,71),
}


@functools.lru_cache(maxsize=None)
def _ordinary_event_objectives(qid):
    from els_server.domain.guild_quests import contains as guild_contains
    from els_server.domain.mentor_quests import contains as mentor_contains
    from els_server.domain.periodic_activities import contains as periodic_contains
    if (erp_scope.scoped(qid) or guild_contains(qid) or mentor_contains(qid)
            or wedding_weekly(qid) or periodic_contains(qid) or qid==54620):
        return frozenset()
    catalog=quest_catalog()
    if sequence(catalog.quest(qid).get('HIDE_QUEST_SKILL',{})):
        return frozenset()
    kinds=frozenset(s['m_eClearType'] for s in catalog.objectives(qid))
    # These rows depend only on the saved counters and this event. Rows with
    # inventory, character, history or account-derived counts stay in the writer.
    return kinds if kinds <= {2,4,6,8,24,26,27,32,46,71} else frozenset()


def _event_objective_counts(row,event,roll_proof):
    from els_server.domain.mainline_subquest_groups import can_progress
    catalog=quest_catalog();qid=row['id'];current=row['objectives']
    counts=dict(current);definition=catalog.quest(qid)
    for sub in catalog.objectives(qid):
        if not can_progress(definition,sub,current):continue
        key=sub['m_iID'];delta=objective_increment(sub,event,roll_proof)
        counts[key]=max(counts[key],delta) if sub['m_eClearType']==71 else min(target(sub),counts[key]+delta)
    return counts


def _prepare_ordinary_progress(db,uid,kind):
    kinds=_EVENT_OBJECTIVES[kind]
    rows=[row for row in erp_scope.active_rows(db,uid) if _ordinary_event_objectives(row[0]).intersection(kinds)]
    if not rows:return {}
    state=_state(db,uid,None,progress_only=True,active_rows=rows)
    by_quest={item['id']:item for item in state['active']}
    return {row:by_quest[row[0]] for row in rows if row[0] in by_quest}


class QuestIncomplete(ValueError):
    """An accepted task still lacks an objective or collection requirement."""

def progress_proof(owner,event_id,proof):
    """Independent accepted deaths may contain identical native payloads."""
    return hashlib.sha256(b'quest-event-v1\0'+struct.pack('>Q',owner)+event_id.encode('utf8')+b'\0'+proof).digest()

def schema_ready(db):
    return db.execute("""SELECT COUNT(*) FROM sqlite_master
       WHERE (type='table' AND name IN ('character_ep','character_quests','completed_quests','quest_actions','quest_progress_events'))
          OR (type='index' AND name='quest_actions_owner_kind_hash')""").fetchone()==(6,)


def ensure(db):
    if schema_ready(db):return
    from els_server.storage.ep_points import ensure as ensure_ep
    ensure_ep(db)
    db.execute('CREATE TABLE IF NOT EXISTS character_quests (owner INTEGER NOT NULL REFERENCES characters(uid), quest INTEGER NOT NULL, accepted_at INTEGER NOT NULL, generation INTEGER NOT NULL, objectives TEXT NOT NULL, PRIMARY KEY(owner,quest))')
    db.execute('CREATE TABLE IF NOT EXISTS completed_quests (owner INTEGER NOT NULL REFERENCES characters(uid), quest INTEGER NOT NULL, completed_at INTEGER NOT NULL, reward_json TEXT NOT NULL, PRIMARY KEY(owner,quest))')
    db.execute('CREATE TABLE IF NOT EXISTS quest_actions (operation_id TEXT PRIMARY KEY, owner INTEGER NOT NULL, kind TEXT NOT NULL, request_hash TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS quest_actions_owner_kind_hash ON quest_actions(owner,kind,request_hash)')
    db.execute('CREATE TABLE IF NOT EXISTS quest_progress_events (owner INTEGER NOT NULL, event_id TEXT NOT NULL, proof_hash TEXT NOT NULL, event_json TEXT NOT NULL, PRIMARY KEY(owner,event_id))')

def completed_ids(db,uid):
    character_uid(uid)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='completed_quests'").fetchone():return frozenset()
    return frozenset(r[0] for r in erp_scope.completed_rows(db,uid))

def load_character(db,uid,account_id=None,*,identity_only=False):
    from els_server.storage.characters import Characters
    from els_server.storage.skill_unlocks import saved_groups
    from els_server.storage.skill_expansion import is_expanded
    from els_server.storage.bag_capacity import saved_capacities
    from els_server.storage.character_projection import owned_role_query,ereda_standing_fields
    if identity_only:
        if not erp_scope.exists(db,'character_owners'):raise ValueError('Quest character owner mapping required')
        query=owned_role_query(with_ereda=False)
    else:
        tables={name for name, in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('character_owners','ereda_board_profiles')")}
        if 'character_owners' not in tables:raise ValueError('Quest character owner mapping required')
        query=owned_role_query(with_ereda='ereda_board_profiles' in tables)
    saved=db.execute(query+' WHERE c.uid=?',(uid,)).fetchone()
    if saved is None:raise ValueError('Unknown owned quest character')
    owner=saved[8]
    if type(owner)is not int or not 1<=owner<2**63 or account_id is not None and(type(account_id)is not int or account_id!=owner):raise ValueError('Quest character owner mismatch')
    row=dict(Characters._row(saved[:8]),account_id=owner,**ereda_standing_fields(saved[9:]))
    if identity_only:return row
    if row['unit_type']==10:
        from els_server.storage.luciel_state import state,active_state
        row['luciel_style']=state(db,uid)['style']
        row['luciel_active_unit']=active_state(db,uid)['active_unit']
    from els_server.storage.achievements import statuses as achievement_statuses
    row['achievement_status']=achievement_statuses(db,owner,(uid,))[uid]
    from els_server.storage.quick_start import participant as quick_start_participant
    row['quick_start']=quick_start_participant(db,uid,owner)
    a=db.execute('SELECT template,evolution,level,experience,potentials FROM character_artifacts WHERE uid=?',(uid,)).fetchone()
    row['artifact']=dict(template=a[0],evolution=a[1],level=a[2],experience=a[3],potentials=json.loads(a[4])) if a else None
    from els_server.storage.ep_points import balance as ep_balance
    ep=ep_balance(db,uid)
    if ep:row['ep']=ep
    from els_server.storage.pvp_official_profiles import wallet
    row['ap'],row['pvp_rank']=wallet(db,uid,owner)
    from els_server.storage.life_stamina import snapshot as life_snapshot
    from els_server.storage.bank_state import account_for
    row['life_stamina']=life_snapshot(db,uid,account_id if account_id is not None else account_for(db,uid))
    row['skill_seal_groups']=saved_groups(db,uid);row['skill_row_expanded']=is_expanded(db,uid);row['bag_capacities']=saved_capacities(db,uid)
    # F5 embeds the same full-unit fields as login/D9. Read current saved
    # state inside this writer, so a quest reward cannot send fixture zeros
    # for the owner's existing profession or account resonance.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='character_owners'").fetchone():
        saved_owner=db.execute('SELECT account_id FROM character_owners WHERE uid=?',(uid,)).fetchone()
        if saved_owner is not None:
            if saved_owner!=(row['account_id'],):raise ValueError('Quest character owner changed during projection')
            from els_server.storage.resonance_state import snapshot as resonance_snapshot
            from els_server.storage.character_projection import skill_trait_fields,skill_page_fields,force_fields,cleared_dungeons,profession_fields
            # Full-unit refreshes retain the same current native combat inputs as login.
            from els_server.storage.titles import equipped as equipped_title,completed_for_equipment
            row['title']=equipped_title(db,uid);row['title_completed_quests']=completed_for_equipment(db,uid)
            row.update(skill_trait_fields(db,row,include_empty=True))
            row.update(skill_page_fields(db,uid,include_single=True))
            row.update(force_fields(db,uid))
            has_records=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dungeon_records'").fetchone() is not None
            row['cleared_dungeons']=cleared_dungeons(db,uid,has_records=has_records)
            row['resonance']=resonance_snapshot(db,uid,saved_owner[0])
            from els_server.domain.normal_fatigue_rules import enabled as normal_fatigue_enabled
            if normal_fatigue_enabled():
                from els_server.storage.normal_fatigue import snapshot as normal_fatigue_snapshot
                row['normal_fatigue']=normal_fatigue_snapshot(db,uid,saved_owner[0])
            from els_server.storage.guild_membership_state import snapshot as guild_snapshot
            row['guild_membership']=guild_snapshot(db,uid,saved_owner[0])
            from els_server.storage.el_search_collection import snapshot as collection_snapshot
            collection=collection_snapshot(db,uid,saved_owner[0])
            if collection is not None:row['el_search_collection']=collection
            row.update(profession_fields(db,uid,saved_owner[0]))
    return row

def current_slots(db,character):
    from els_server.domain.skill_rules import upgraded_slots
    from els_server.domain.character_rules import default_slots
    row=db.execute('SELECT payload FROM skill_slots WHERE uid=?',(character['uid'],)).fetchone()
    return upgraded_slots(struct.unpack('>22i',row[0]),character) if row else default_slots(character)

def load_quest_eligibility(db, uid, account_id):
    """Read only the owned facts needed to decide story admission."""
    from els_server.storage.guild_membership_state import snapshot as guild_membership
    from els_server.storage.quick_start import participant
    from els_server.storage.resonance_state import snapshot as resonance
    from els_server.storage.skill_unlocks import saved_groups

    character=load_character(db,uid,account_id,identity_only=True)
    owner=character['account_id']
    character['quick_start']=participant(db,uid,owner)
    character['skill_seal_groups']=saved_groups(db,uid)
    character['guild_membership']=guild_membership(db,uid,owner)
    character['resonance']=resonance(db,uid,owner)
    return character


def _inventory_count(items,template,*,quest=None):
    from els_server.domain.item_expiration import expired
    from els_server.domain.item_locks import locked
    return sum(i['count'] for i in items if i['template']==template and i['group']!=9 and not expired(i) and not locked(i) and (quest!=25600 or i['group']==3))

def _state(db,uid,items,*,now=None,progress_only=False,character=None,quest_ids=None,active_rows=None,actor_identity=None,claim_id=None,equipped_items=None,active_ids_only=False,level=None):
    with _table_snapshot(db):
        from els_server.domain.guild_quests import ADVENTURERS,weekly as guild_weekly
        from els_server.domain.guild_rules import week as guild_week
        from els_server.domain.periodic_activities import period as quest_period
        now=int(time.time())if now is None else now
        if claim_id is not None:
            quest_ids={claim_id}
            active_rows=erp_scope.active_rows(db,uid,quest_ids=quest_ids)
        active=[];career=None;seals=None;partial=False
        collection_counts=[];guide_facts={}
        completed=None;receipt_ids=None
        def inventory():
            nonlocal equipped_items
            if items is not None:return items
            if equipped_items is None:
                from els_server.storage.inventory_state import load_equipped_items
                equipped_items=load_equipped_items(db,uid)
            return equipped_items
        def character_view(*,guide=False):
            nonlocal character,partial
            if guide and (character is None or partial):
                from els_server.storage.growth_guide import character_inputs
                character=character_inputs(db,uid);partial=False
            if character is None:
                # Career/seal counters consume identity, Artifact validation and
                # owned seals. Native full-unit/reward projections stay in their
                # original loader; guide objectives load their narrower inputs.
                character=dict(actor_identity)if actor_identity is not None else load_character(db,uid,identity_only=True)
                a=db.execute('SELECT template,evolution,level,experience,potentials FROM character_artifacts WHERE uid=?',(uid,)).fetchone()
                character['artifact']=dict(template=a[0],evolution=a[1],level=a[2],experience=a[3],potentials=json.loads(a[4]))if a else None
                from els_server.storage.skill_unlocks import saved_groups
                character['skill_seal_groups']=saved_groups(db,uid);partial=True
            return character
        for q,at,g,raw in (erp_scope.active_rows(db,uid)if active_rows is None else active_rows):
            from els_server.domain.periodic_activities import visible as periodic_visible
            if not periodic_visible(q,at,now,active=True):continue
            if (guild_weekly(q)or q==54620)and guild_week(at)!=guild_week(now):continue
            if q==ADVENTURERS:
                from els_server.storage.guild_quests import active_daily
                if not active_daily(db,uid,at,now):continue
            if wedding_weekly(q):
                from els_server.storage.wedding_quests import visible
                if not visible(db,uid,now,q):continue
            if quest_ids is not None and q not in quest_ids:continue
            definition=quest_catalog().quest(q);hide=sequence(definition.get('HIDE_QUEST_SKILL',{}))
            if hide:
                if seals is None:
                    from els_server.domain.skill_unlocks import unsealed_skills
                    seals=set(unsealed_skills(character_view()))
                if skill_quest_hidden(character_view(),definition,seals):continue
            if active_ids_only:
                active.append(q)
                continue
            counts={int(k):v for k,v in json.loads(raw).items()}
            subs=quest_catalog().objectives(q)
            if set(counts)!={sub['m_iID'] for sub in subs}:raise ValueError('Invalid persisted quest objective keys')
            for sub in subs:
                if sub['m_eClearType']==80:
                    from els_server.domain.tutorial_memory8_finale import receipt_progress
                    if receipt_ids is None:
                        if not progress_only and claim_id is None:
                            character_uid(uid)
                            if erp_scope.exists(db,'completed_quests'):
                                completed=erp_scope.completed_rows(db,uid)
                            receipt_ids=frozenset(row[0] for row in completed or ())
                        else:
                            receipt_ids=completed_ids(db,uid)
                    counts[sub['m_iID']]=receipt_progress(sub,receipt_ids)
            if set(counts)!={s['m_iID'] for s in subs} or any(type(n) is not int or not 0<=n<=target(s) for s in subs for n in [counts[s['m_iID']]]):raise ValueError('Invalid persisted quest objectives')
            for s in subs:
                if s['m_eClearType']==3:
                    template=s['m_ClearCondition']['m_iCollectionItemID']
                    collection_counts.append((counts,s['m_iID'],template,q,target(s)))
                elif s['m_eClearType']==46:counts[s['m_iID']]=1
                elif s['m_eClearType']==31:
                    # Same-owner, same-transaction state; saved/client counters
                    # cannot satisfy a level objective. No level/EXP mutation.
                    if level is None:level=db.execute('SELECT level FROM characters WHERE uid=?',(uid,)).fetchone()[0]
                    counts[s['m_iID']]=int(level>=s['m_ClearCondition']['m_iCharLevel'])
                elif s['m_eClearType']==70:
                    # The native objective sums the selected character's active
                    # page, including points invested before accepting the task.
                    points=0
                    if erp_scope.exists(db,'resonance2026_characters'):
                        from els_server.domain.resonance_allocation_flow import profiles
                        pages=profiles(db).pages.read(erp_scope.account(db,uid),uid)
                        if pages is not None and pages.enabled:
                            points=sum(count for _,count in pages.selected().points)
                    counts[s['m_iID']]=min(target(s),points)
                if s['m_eClearType']==38:
                    from els_server.domain.guild_task35630 import joined
                    counts[s['m_iID']]=joined(db,uid,q,s)
                if s['m_eClearType']==81:
                    from els_server.domain.growth_guide import objective as guide_objective
                    if guide_objective(s):
                        from els_server.storage.growth_guide import saved_progress
                        if career is None:career=character_view()
                        counts[s['m_iID']]=saved_progress(db,uid,s,career)
                        continue
                    from els_server.domain.tutorial_progression import career_progress
                    if career is None:career=character_view()
                    if s['m_iID']==52702:
                        from els_server.domain.el_search_collection import career_progress as collection_career_progress
                        counts[s['m_iID']]=collection_career_progress(s,career)
                    else:counts[s['m_iID']]=career_progress(s,career)
                if s['m_eClearType']==121:
                    from els_server.domain.el_search_collection import ep_target
                    from els_server.storage.ep_points import balance as current_ep
                    counts[s['m_iID']]=min(ep_target(s),current_ep(db,uid))
                if s['m_eClearType']==110:
                    a=db.execute('SELECT evolution FROM character_artifacts WHERE uid=?',(uid,)).fetchone()
                    counts[s['m_iID']]=min(target(s),a[0] if a else 0)
                if s['m_eClearType'] in (82,107,109,117):
                    from els_server.domain.growth_guide import objective as guide_objective
                    if guide_objective(s):
                        from els_server.storage.growth_guide import saved_progress
                        career=character_view(guide=s['m_eClearType']in(82,109))
                        counts[s['m_iID']]=saved_progress(db,uid,s,career,items=inventory()if s['m_eClearType']==109 else None,facts=guide_facts)
            from els_server.domain.periodic_activities import contains as periodic_contains
            active.append(dict(id=q,owner=uid,accepted_at=at,generation=g,objectives=counts,**({'projection_owner':uid} if q in (25600,25601,25602,25610,25611,25612,37100,45000,54620) or periodic_contains(q) else {})))
        if active_ids_only:return frozenset(active)
        # Resolve the admitted objectives first, then load their exact item
        # templates together. No query or full-bag encoding per objective.
        if collection_counts:
            templates=tuple(sorted({row[2]for row in collection_counts}))
            collected=items if items is not None else load_items(db,uid,item_templates=templates)
            for counts,sub_id,template,quest,limit in collection_counts:
                counts[sub_id]=min(limit,_inventory_count(collected,template,quest=quest))
        owners=erp_scope.quest_owners(db,uid,(row['id']for row in active))
        for row in active:row['owner']=owners[row['id']]
        if progress_only:return dict(active=active)
        from els_server.domain.periodic_activities import catalog as periodic_catalog, visible as periodic_visible
        if claim_id is not None and not erp_scope.scoped(claim_id):
            completed=db.execute('SELECT quest,completed_at FROM completed_quests WHERE owner=? AND quest=?',(uid,claim_id))
        elif completed is None:
            completed=erp_scope.completed_rows(db,uid)
        # Ordinary completion history has no periodic deadline. Only run
        # calendar rules for the same three families used by the live policy.
        data=periodic_catalog()
        periodic_ids=frozenset(data['weekly_ids']+data['pass_ids']+data['ordinary_weekly_ids'])
        done=[dict(id=q,completed_at=at) for q,at in completed
              if (claim_id is None or q==claim_id)
              and (q not in periodic_ids or periodic_visible(q,at,now,active=False))
              and(q!=ADVENTURERS or quest_period(at,1)==quest_period(now,1))
              and((not guild_weekly(q)and not wedding_weekly(q)and q!=54620)or guild_week(at)==guild_week(now))]
        state=dict(active=active,completed=done)
        if claim_id is not None:return state
        from els_server.storage.weapon_growth import snapshot as weapon_growth_snapshot
        growth=weapon_growth_snapshot(db,uid,items)
        if growth['item_active'] or growth['item_completed']:state.update(growth)
        return state

class _CompletedMembership:
    def __init__(self,db,owner,*,include_account=True):
        self.db=db
        self.owner=owner
        self.include_account=include_account

    def __contains__(self,quest):
        if not erp_scope.exists(self.db,'completed_quests'):return False
        if self.include_account and erp_scope.scoped(quest):
            return quest in completed_ids(self.db,self.owner)
        return self.db.execute(
            'SELECT 1 FROM completed_quests WHERE owner=? AND quest=?',
            (self.owner,quest)).fetchone() is not None


class QuestState:
    def __init__(self,path,uid=1001,*,account_id=None,account_source_guard=None):
        self.path=path;self.uid=character_uid(uid);self.account_id=account_id;self.account_source_guard=account_source_guard

    def snapshot(self,*,committed_version=None):
        from els_server.storage.read_scope import quest_notification_projection
        return quest_notification_projection(self,self._snapshot,projection='quest-state',committed_version=committed_version)

    def _snapshot(self):
        # Existing quest snapshots are projections, not mutations. The same
        # read-only consumer is already used by notification_snapshot; only
        # an uninitialized store needs the original schema writer below.
        with snapshot_connection(self.path) as db:
            db.execute('BEGIN')
            tables=('character_ep','character_quests','completed_quests','quest_actions','quest_progress_events')
            if all(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(t,)).fetchone()for t in tables):
                with _table_snapshot(db):
                    identity=load_character(db,self.uid,self.account_id,identity_only=True)
                    return _state(db,self.uid,None,actor_identity=identity)
        with closing(sqlite3.connect(self.path,timeout=10)) as db:
            with write_transaction(db):
                character=load_character(db,self.uid,self.account_id);ensure(db)
                return _state(db,self.uid,load_items(db,self.uid),character=character)

    def notification_snapshot(self,*,quest_ids=None):
        # Source-specific observers only consume these active objectives.
        # Read them fresh; full notification consumers retain their scope.
        if quest_ids is not None:return self._notification_snapshot(quest_ids=quest_ids)
        from els_server.storage.read_scope import quest_notification_projection
        return quest_notification_projection(self,self._notification_snapshot)

    def _notification_snapshot(self,*,quest_ids=None):
        # Existing task state only: no initialization, completion or rewards.
        with snapshot_connection(self.path) as db:
            db.execute('BEGIN')
            with _table_snapshot(db):
                identity=load_character(db,self.uid,self.account_id,identity_only=True)
                if not all(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(t,)).fetchone() for t in ('character_quests','completed_quests')):return dict(active=[],completed=[])
                return _state(db,self.uid,None,actor_identity=identity,
                              quest_ids=quest_ids,progress_only=quest_ids is not None)

    def completed(self):
        with snapshot_connection(self.path) as db:
            load_character(db,self.uid,self.account_id,identity_only=True);return completed_ids(db,self.uid)

    @contextmanager
    def completed_membership(self):
        # Admission asks whether each prerequisite is complete. Keep the
        # owner and its point reads on one committed source snapshot.
        with snapshot_connection(self.path) as db:
            db.execute('BEGIN')
            with _table_snapshot(db):
                load_character(db,self.uid,self.account_id,identity_only=True)
                yield _CompletedMembership(db,self.uid)

    def passive_objective_kinds(self):
        """Read active observation needs without a writer lock or schema edits."""
        with snapshot_connection(self.path) as db:
            db.execute('BEGIN')
            with _table_snapshot(db):
                load_character(db,self.uid,self.account_id,identity_only=True)
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='character_quests'").fetchone():return frozenset()
                return frozenset(s['m_eClearType'] for qid,at,g,raw in erp_scope.active_rows(db,self.uid)
                                 for s in quest_catalog().objectives(qid))

    def collection_snapshot(self,*,include_growth=False,previous_growth=None):
        """Read one consistent view without creating tables or taking a writer lock."""
        with snapshot_connection(self.path) as db:
            db.execute('BEGIN')
            with _table_snapshot(db):
                character=load_character(db,self.uid,self.account_id,identity_only=True)
                present=erp_scope.exists(db,'character_quests')
                collection_ids=collection_quest_ids()
                growth=None
                incremental=not include_growth
                if include_growth and previous_growth is not None:
                    from els_server.storage.weapon_growth import snapshot as growth_snapshot
                    from els_server.domain.weapon_growth import needs_collection_initialization
                    growth=growth_snapshot(db,self.uid,None)
                    incremental=not needs_collection_initialization(previous_growth,growth)
                if incremental:
                    active=erp_scope.active_rows(db,self.uid,quest_ids=collection_ids) if present else ()
                    rows=_state(db,self.uid,None,progress_only=True,quest_ids=collection_ids,
                                active_rows=active,actor_identity=character,level=character['level'])['active'] if active else []
                    return (rows,growth) if include_growth else rows
                active=erp_scope.active_rows(db,self.uid) if present else ()
                if present:
                    # Resolve each objective's inputs lazily in this same SQL
                    # snapshot; a pickup does not need the complete unit/bag.
                    state=_state(db,self.uid,None,active_rows=active,actor_identity=character,level=character['level'])
                else:
                    from els_server.storage.weapon_growth import snapshot as growth_snapshot
                    state=dict(active=[],completed=[],**growth_snapshot(db,self.uid,None))
                rows=[row for row in state['active'] if row['id'] in collection_ids]
                state.setdefault('item_active',[]);state.setdefault('item_completed',[])
                return rows,state

    def action(self,kind,request,operation_id,encode,*,now=None,location=None,transaction=None,root_notice=False,native_unit_reply=False,claim_guard=None):
        if kind not in ('accept','abandon','claim'):raise ValueError('Quest action')
        if not isinstance(operation_id,str) or not 1<=len(operation_id)<=200:raise ValueError('Quest operation identity')
        now=int(time.time()) if now is None else now
        if type(now) is not int or not 0<now<2**63:raise ValueError('Quest timestamp')
        digest=hashlib.sha256(json.dumps([self.uid,kind,request],sort_keys=True).encode()).hexdigest()
        uid=self.uid;qid=request['quest'];q=quest_catalog().quest(qid)
        if root_notice and (kind!='accept' or qid not in (52700,37100) or transaction is None):
            raise ValueError('Root notice requires its existing arrival accept transaction')
        from els_server.domain.photo_zone_catalog import quests as photo_quests
        photo_scoped=str(qid)in photo_quests()
        def photo_guard(db):
            if not callable(self.account_source_guard):raise ValueError('Studio quest requires current actor guard')
            self.account_source_guard(db)
        if qid in range(169600,169605) and kind=='abandon':raise ValueError('Quick Start automatic task cannot be abandoned')
        if qid==22164 and kind=='accept':raise ValueError('Retired22164 retains saved readers only')
        from els_server.domain.epic_skip import requested as skip_requested,reward as skip_reward
        from els_server.domain.mentor_quests import contains as mentor_contains
        from els_server.domain.guild_quests import contains as guild_contains
        skipping=kind=='claim' and skip_requested(request)
        def skip_guard(db):
            if not callable(self.account_source_guard) or type(self.account_id) is not int or self.account_id<=0:
                raise ValueError('Epic skip requires current actor/session guard')
            self.account_source_guard(db)
        # Ordinary actions mutate inventory only after this snapshot is used.
        # Account-scoped handlers may prepare other state before reading it.
        ordinary=ordinary_action(qid,photo_scoped=photo_scoped,skipping=skipping)
        from els_server.domain.periodic_activities import pass_experience_claim
        pass_claim=(kind=='claim' and native_unit_reply and transaction is None and not skipping
                    and pass_experience_claim(q))
        claim_templates=None
        narrow_character=False
        if ordinary and kind=='claim':
            from els_server.domain.growth_guide import contains as guide_claim
            from els_server.domain.periodic_activities import contains as periodic_claim
            subs=quest_catalog().objectives(qid)
            # These objectives use saved counters, exact item prerequisites
            # and the established story eligibility fields. Guide, career and
            # special task projections keep their existing full Unit.
            narrow_character=(q['m_eQuestType'] in (0,1,3,5)
                and not q['Reward'].get('m_eChangeUnitClass')
                and not guide_claim(qid) and not periodic_claim(qid)
                and all(s['m_eClearType'] in (1,2,3,4,6,8,24,26,27,31,32,46,71,80,110) for s in subs))
            # Adaptation objectives read the equipped projection and selected
            # effects. Leave their original inventory input in place.
            if not any(sub['m_eClearType']==109 for sub in subs):
                templates={sub['m_ClearCondition']['m_iCollectionItemID'] for sub in subs if sub['m_eClearType']==3}
                templates.add(q['QuestCondition'].get('m_iConditionItemID',0))
                claim_templates=tuple(sorted(templates-{0}))

        def claim_inventory(db):
            if claim_templates is None:return load_items(db,uid)
            with clock_stage('quest_claim_required_items'):
                return load_items(db,uid,item_templates=claim_templates) if claim_templates else []

        unit_reply=native_unit_reply and (narrow_character or pass_claim) and transaction is None

        def claim_character(db,*,narrow):
            if narrow:
                with clock_stage('quest_claim_eligibility'):
                    return load_quest_eligibility(db,uid,self.account_id)
            return load_character(db,uid,self.account_id)

        def project(db):
            if kind!='claim' or not schema_ready(db):
                load_character(db,uid,self.account_id,identity_only=True)
                return (load_items(db,uid),None,None),False
            with _table_snapshot(db):
                character=claim_character(db,narrow=narrow_character)
                items=claim_inventory(db)
                before=_state(db,uid,items,now=now,character=character,claim_id=qid)
                # The exact completed replay still encodes the whole Unit.
                replay=bool(before['completed']) and db.execute(
                    'SELECT owner,kind,request_hash FROM quest_actions WHERE operation_id=?',(operation_id,)
                ).fetchone()==(uid,kind,digest)
                if replay:
                    if narrow_character:character=load_character(db,uid,self.account_id)
                    if claim_templates is not None and not unit_reply:items=load_items(db,uid)
                return (items,character,before),replay
        with _action_connection(self.path,transaction,project if ordinary else None) as (db,prepared,read_only):
            if claim_guard is not None:claim_guard(db)
            if photo_scoped:photo_guard(db)
            prepared_items,prepared_character,prepared_state=prepared if prepared is not None else (None,None,None)
            # F5 encodes the Unit's equipment and a separate inventory delta.
            # Other callers and saves with triggers keep the full projection.
            scoped_reply=unit_reply and (prepared is not None or not _has_triggers(db))
            if root_notice:
                character=load_quest_eligibility(db,uid,self.account_id)
            elif prepared_character is not None:
                character=prepared_character
            elif pass_claim and scoped_reply:
                character=load_quest_eligibility(db,uid,self.account_id)
            else:
                character=claim_character(db,narrow=narrow_character and transaction is None and not _has_triggers(db))
            announcements=[]
            if qid in range(169600,169605):
                if not callable(self.account_source_guard):raise ValueError('Quick Start current actor guard required')
                self.account_source_guard(db)
            if qid==35630:
                from els_server.domain.guild_task35630 import action_guard as guild_action_guard
                guild_action_guard(self,db,kind,request)
            if skipping:skip_guard(db)
            ensure(db)
            from els_server.storage.periodic_quest_scope import prepare as periodic_prepare
            periodic_prepare(self,db,qid,operation_id,kind,now)
            if qid==54620:
                from els_server.storage import pet_battle_quest_scope as pet_weekly_tasks
                pet_weekly_tasks.prepare(self,db,operation_id,kind,now)
            if wedding_weekly(qid):
                from els_server.storage import wedding_quests as wedding_tasks
                wedding_tasks.before_action(self,db,operation_id,kind,now,qid)
            if mentor_contains(qid):
                from els_server.storage import mentor_quests as mentor_tasks
                mentor_tasks.before_action(self,db,qid,operation_id,kind,now)
            if guild_contains(qid):
                from els_server.storage.guild_quests import before_action as guild_before_action,after_action as guild_after_action
                guild_before_action(self,db,qid,operation_id,kind,now)
            if qid==26770:
                from els_server.domain.housing_room_quest import before_action as housing_before_action
                housing_before_action(db,uid,self.account_id,kind,self.account_source_guard)
            if qid==52700:
                from els_server.storage.el_search_collection import before_action as collection_before_action
                collection_before_action(db,uid,self.account_id,kind,self.account_source_guard)
            if erp_scope.scoped(qid):erp_scope.before_action(db,uid,self.account_id,kind,self.account_source_guard,qid=qid)
            if location is None:location=('town',db.execute('SELECT town FROM location WHERE uid=?',(uid,)).fetchone()[0])
            old=db.execute('SELECT owner,kind,request_hash FROM quest_actions WHERE operation_id=?',(operation_id,)).fetchone()
            if old and old!=(uid,kind,digest):raise ValueError('Conflicting quest retry')
            if root_notice:
                template=q['QuestCondition'].get('m_iConditionItemID')
                items=load_items(db,uid,item_templates=(template,)) if template else []
            else:items=claim_inventory(db) if prepared_items is None else prepared_items
            # A claim consults only the requested task before its guarded
            # mutation. The final F5/2B still projects the complete state.
            before=prepared_state
            if before is None:
                if root_notice:
                    before=_state(db,uid,None,now=now,actor_identity=character,claim_id=qid)
                else:
                    before=_state(db,uid,items,now=now,character=character,claim_id=qid if kind=='claim' else None)
            active=next((r for r in before['active'] if r['id']==qid),None)
            done=next((r for r in before['completed'] if r['id']==qid),None);replayed=bool(old)
            from els_server.gameplay_observations import quest_snapshot
            quest_snapshot(kind,q,character,active,done,location,items=items)
            awards=[];consumed=[]
            stage_changed=False;previous_class=None;accepted_after=()
            followup_projection=None
            if not old:
                if kind=='accept':
                    if done:raise ValueError('Quest already rewarded')
                    completed=completed_ids(db,uid)
                    quest_snapshot(kind,q,character,active,done,location,completed=completed,items=items)
                    require_eligible(character,q,completed,items,location=location)
                    if request.get('npc') not in (q['m_eStartNPCID'],10025) and q['m_eStartNPCID']!=0:raise ValueError('Quest start NPC mismatch')
                    from els_server.domain.job_quests import catalog as job_catalog
                    if str(qid) in job_catalog()['quests'] and any(
                        row['id']!=qid and quest_catalog().quest(row['id'])['m_eQuestType'] in (2,9) for row in before['active']):
                        raise ValueError('Another class advancement quest is active')
                    if active:replayed=True
                    else:
                        if not acceptance_available(q,before['active']):raise ValueError('Side quest capacity')
                        counts={s['m_iID']:0 for s in quest_catalog().objectives(qid)}
                        for s in quest_catalog().objectives(qid):
                            if s['m_eClearType']==24 and location[0]=='town' and location[1] in sequence(s['m_ClearCondition']['m_eVillageID']):counts[s['m_iID']]=1
                        # Admitted town dialogue receipts bind a unique accepted action,
                        # including abandon/reaccept within one wall-clock second.
                        from els_server.domain.town_dialogue import catalog as town_catalog
                        from els_server.domain.mainline_find_npc import catalog as find_catalog
                        generation=now if qid!=26770 and qid!=35630 and qid not in (25600,25601,25602,25610,25611,25612,45000,54620) and not wedding_weekly(qid) and str(qid) not in town_catalog()['quests'] and qid not in find_catalog()['quest_ids']and not guild_contains(qid)and not mentor_contains(qid)else db.execute('SELECT COALESCE(MAX(rowid),0)+1 FROM quest_actions').fetchone()[0]
                        erp_scope.insert_active(db,uid,qid,now,generation,json.dumps(counts,sort_keys=True))
                elif kind=='abandon':
                    if done:raise ValueError('Completed quest cannot be abandoned')
                    erp_scope.delete_active(db,uid,qid)
                elif done:replayed=True
                else:
                    # 3046B60 ->7CFF80 forwards skip in the SECOND F4 flag.
                    # The first native flag remains an unsupported mode.
                    if request.get('flags',(0,))[0]:raise ValueError('Unsupported quest completion mode')
                    if active is None:raise ValueError('Quest has not been accepted')
                    if narrow_character or pass_claim and scoped_reply:
                        completed=_CompletedMembership(db,uid)
                    else:
                        completed=completed_ids(db,uid)
                    quest_snapshot(kind,q,character,active,done,location,completed=completed,items=items)
                    require_eligible(character,q,completed,items,location=location,check_location=request.get('npc')!=0)
                    # 3030D10 forwards the quest window's NPC context as-is;
                    # remote/quick completion uses zero (no NPC conversation).
                    if request.get('npc') not in (0,q['m_eEndNPCID'],10025):raise ValueError('Quest end NPC mismatch')
                    subs=quest_catalog().objectives(qid)
                    quest_snapshot(kind,q,character,active,done,location,completed=completed,items=items,objectives=subs)
                    reward=skip_reward(character,q,quest_catalog()) if skipping else q['Reward']
                    if not skipping and any(active['objectives'][s['m_iID']]<target(s) for s in subs):raise QuestIncomplete('Quest objectives are incomplete')
                    from els_server.domain.quest_selection import selected_rewards
                    selection=selected_rewards(q,request.get('choices',()),character=character)
                    # Real collection items are consumed in the same transaction;
                    # quest-only drops live in the task counters, never the bag.
                    needs={}
                    for s in (() if skipping else subs):
                        if s['m_eClearType']==3:
                            template=s['m_ClearCondition']['m_iCollectionItemID'];needs[template]=needs.get(template,0)+target(s)
                    for template,n in needs.items():
                        if _inventory_count(items,template,quest=qid)<n:raise QuestIncomplete('Quest collection changed')
                        # Approved local45000 rule: possession is checked on
                        # this recipient's current bag, without a material debit.
                        if qid==45000:continue
                        from els_server.domain.item_locks import locked
                        from els_server.domain.item_expiration import expired
                        for item in items:
                            if item['template']!=template or item['group']==9 or locked(item) or expired(item) or qid==25600 and item['group']!=3:continue
                            from els_server.domain.cartridge_registration_rules import require_unbound
                            require_unbound(db,item['uid'])
                            take=min(n,item['count']);n-=take
                            if take==item['count']:
                                from els_server.storage.item_expiration import forget
                                from els_server.storage.item_locks import forget as forget_lock
                                forget(db,item['uid']);forget_lock(db,item['uid']);db.execute('DELETE FROM inventory_items WHERE owner=? AND uid=?',(uid,item['uid']))
                                consumed.append(((item['group'],item['slot']),None))
                            else:
                                db.execute('UPDATE inventory_items SET count=count-? WHERE owner=? AND uid=?',(take,uid,item['uid']));consumed.append(((item['group'],item['slot']),dict(item,count=item['count']-take)))
                            if not n:break
                    if qid==52700:
                        from els_server.storage.el_search_collection import activate as activate_collection
                        activate_collection(db,uid,self.account_id,character,now)
                    if any(reward.get(k,0) for k in ('m_iSP','m_iBuff')):raise ValueError('Unsupported native quest reward')
                    ep=reward.get('m_iEP',0)
                    from els_server.storage.ep_points import credit as credit_ep
                    credit_ep(db,uid,ep)
                    from els_server.domain.inventory_items import VERIFIED_TEMPLATES,TEMPLATE_BAG_GROUPS
                    plan=[]
                    from els_server.domain.periodic_activities import ordinary_weekly
                    for r in (()if mentor_contains(qid)or wedding_weekly(qid)or qid==54620 or ordinary_weekly(qid) else sequence(reward.get('m_vecItem',{}))+selection):
                        t=r['m_iItemID']
                        if r['m_sSocketOption'] or t not in VERIFIED_TEMPLATES:raise ValueError('Unverified native quest reward item')
                        if r['m_iPeriod']:
                            if guild_contains(qid):
                                from els_server.domain.guild_quests import timed_plan
                                plan.append(timed_plan(q,r,now))
                            elif qid==39480:
                                from els_server.domain.reselection_quest import timed_plan
                                plan.append(timed_plan(q,r,now=now))
                            elif qid in (32030,35490):
                                from els_server.domain.special_quest_rewards import timed_plan
                                plan.append(timed_plan(q,r,now=now))
                            else:
                                from els_server.domain.travel_pass import quest_reward_plan
                                plan.append(quest_reward_plan(q,r,now=int(time.time())))
                        else:plan.append(dict(template=t,metadata=VERIFIED_TEMPLATES[t],quantity=r['m_iQuantity'],group=TEMPLATE_BAG_GROUPS[t]))
                    from els_server.domain.growth_guide import contains as guide_contains
                    if mentor_contains(qid):awards=mentor_tasks.grant(self,db,qid,operation_id,now)
                    elif wedding_weekly(qid):awards=wedding_tasks.grant(self,db,operation_id,now,qid)
                    elif qid==54620:awards=pet_weekly_tasks.grant(self,db,operation_id,now)
                    elif ordinary_weekly(qid):awards=erp_scope.grant_weekly(self,db,qid,operation_id,now)
                    elif plan:
                        with clock_stage('quest_reward_items'):
                            awards=grant_items(db,plan,uid,growth_guide_quest=qid if guide_contains(qid)else None,
                                              scoped_stacks=ordinary and not _has_triggers(db))
                    ed,xp=reward['m_iED'],reward['m_iEXP']
                    if any(type(v) is not int or v<0 for v in (ed,xp)):raise ValueError('Quest reward balance')
                    # Ordinary EXP uses the same current-client level ceiling
                    # as normal combat. Never reduce an existing saved balance,
                    # or reinterpret ordinary quest EXP as an ERP source.
                    from els_server.game_data import client_data
                    ordinary_limit=min(2**31-1,client_data().thresholds[-1])
                    saved_experience=db.execute('SELECT experience FROM reward_balances WHERE uid=?',(uid,)).fetchone()[0]
                    if type(saved_experience) is not int or not 0<=saved_experience<2**63:raise ValueError('Quest saved experience')
                    xp=min(xp,max(0,ordinary_limit-saved_experience))
                    db.execute('UPDATE reward_balances SET ed=ed+?,experience=experience+?,revision=revision+1 WHERE uid=?',(ed,xp,uid))
                    if xp:
                        from els_server.game_data import client_data
                        experience=db.execute('SELECT experience FROM reward_balances WHERE uid=?',(uid,)).fetchone()[0]
                        level=client_data().level_for_experience(experience)
                        old_level=db.execute('SELECT level FROM characters WHERE uid=?',(uid,)).fetchone()[0]
                        changed=db.execute('UPDATE characters SET level=?,revision=revision+1 WHERE uid=? AND level<?',(level,uid,level)).rowcount
                        if changed:
                            from els_server.storage.normal_fatigue import level_up as normal_fatigue_level_up
                            normal_fatigue_level_up(db,self.path,uid,self.account_id,'quest:'+operation_id,digest,old_level,level)
                            from els_server.domain.gameplay_announcements import progression
                            announcements.extend(progression(db,uid,ordinary=(old_level,level)))
                    if reward.get('m_eChangeUnitClass',0):
                        from els_server.storage.careers import apply_quest_transition
                        old_career,new_career=apply_quest_transition(db,uid,q)
                        if old_career['unit_class']!=new_career['unit_class']:
                            previous_class=old_career['unit_class']
                        stage_changed=(old_career['transcendence'],old_career['master'])!=(new_career['transcendence'],new_career['master'])
                    from els_server.storage.artifact_progression import complete_quest as complete_artifact_quest
                    complete_artifact_quest(db,uid,qid)
                    erp_scope.delete_active(db,uid,qid)
                    saved_reward=dict(ed=ed,experience=xp,items=awards,consumed_positions=[pos for pos,_ in consumed])
                    if skipping:saved_reward['skipped']=True
                    if selection:saved_reward['selected_templates']=[r['m_iItemID'] for r in selection]
                    if ep:saved_reward['ep']=ep
                    erp_scope.insert_completed(db,uid,qid,now,saved_reward)
                    from els_server.storage.season_pass import advance as pass_advance
                    pass_advance(self,db,'quest',qid,now)
                    if guild_contains(qid)and reward.get('m_iGuildHonorPoint',0):
                        from els_server.storage.guild_quests import honor as guild_honor
                        guild_honor(db,uid,reward['m_iGuildHonorPoint'],operation_id,0xf4,digest,now,notices=announcements)
                    from els_server.storage.epic_followups import accept_after_reward,has_followups
                    if not erp_scope.scoped(qid) and has_followups(q):
                        with clock_stage('quest_claim_followups'):
                            moment=int(time.time())
                            with _table_snapshot(db):
                                with clock_stage('quest_followup_character'):
                                    next_character=load_character(db,uid,self.account_id)
                                with clock_stage('quest_followup_inventory'):
                                    next_items=load_items(db,uid,bag_groups=(9,24)) if scoped_reply else load_items(db,uid)
                            def prerequisite_items(template):
                                return load_items(db,uid,item_templates=(template,))
                            with clock_stage('quest_followup_accept'):
                                accepted_after=accept_after_reward(db,uid,qid,next_character,
                                    prerequisite_items if scoped_reply else next_items,location,now)
                            # Followups and the action receipt only insert task
                            # rows. Saved triggers and crossing a timed-item
                            # boundary require the ordinary second projection.
                            if ordinary and not _has_triggers(db):
                                followup_projection=moment,next_character,next_items
                if kind=='claim' and qid in range(169600,169605):
                    from els_server.storage.quick_start import accept_next
                    accepted_after+=accept_next(db,uid,now)
                db.execute('INSERT INTO quest_actions VALUES (?,?,?,?)',(operation_id,uid,kind,digest))
            if wedding_weekly(qid):wedding_tasks.after_action(self,db,operation_id,kind,now,qid)
            # Accept/abandon only change quest rows in this writer. Reuse the
            # already fully validated bag; a saved SQL trigger may change it,
            # and rewards/claims retain their original complete reload.
            if root_notice:
                # Arrival uses only the accepted row in F0/F3. Read that row
                # with the ordinary active-objective projection and guards.
                ids={qid}
                if _has_triggers(db):character=load_character(db,uid,self.account_id)
                state=_state(db,uid,None,now=now,progress_only=True,quest_ids=ids,actor_identity=character,
                             active_rows=erp_scope.active_rows(db,uid,quest_ids=ids))
            else:
                if not read_only:
                    with clock_stage('quest_action_final_projection'):
                        if followup_projection is not None and followup_projection[0]==int(time.time()):
                            _,character,items=followup_projection
                        else:
                            with _table_snapshot(db):
                                if scoped_reply:items=load_items(db,uid,bag_groups=(9,24))
                                elif kind=='claim' or _has_triggers(db):items=load_items(db,uid)
                                character=load_character(db,uid,self.account_id)
                elif scoped_reply:items=load_items(db,uid,bag_groups=(9,24))
                with clock_stage('quest_action_final_state'):
                    state=_state(db,uid,None if scoped_reply else items,now=now,character=character,
                                 equipped_items=items if scoped_reply else None)
            career_refresh=previous_class is not None
            if kind=='claim' and replayed:
                saved=erp_scope.reward_row(db,uid,qid)
                if saved:
                    saved=json.loads(saved[0]);ids={i['uid'] for i in saved['items']}
                    positions=tuple(map(tuple,saved.get('consumed_positions',())))
                    current=items
                    if scoped_reply:
                        # The saved reward still names the delta. Read its
                        # currently owned UIDs and occupants, not old bodies.
                        wanted=set(ids)
                        if positions:
                            marks=','.join('(?,?)' for _ in positions)
                            wanted.update(i for i, in db.execute('SELECT uid FROM inventory_items WHERE owner=? '
                                'AND (bag_group,slot) IN (VALUES '+marks+')',(uid,*(n for pos in positions for n in pos))))
                        current=load_items(db,uid,item_uids=tuple(sorted(wanted))) if wanted else []
                    awards=[i for i in current if i['uid'] in ids]
                    by_position={(i['group'],i['slot']):i for i in current}
                    consumed=[(pos,by_position.get(pos)) for pos in positions]
                    career_refresh=bool(q['Reward'].get('m_eChangeUnitClass',0))
            result=dict(replayed=replayed,state=state)
            if not root_notice:
                from els_server.storage.reward_state import validate_balances
                balances=validate_balances(db.execute('SELECT ed,experience,revision FROM reward_balances WHERE uid=?',(uid,)).fetchone())
                result.update(character=character,balances=balances,items=items,updates=awards,consumed=consumed,slots=current_slots(db,character))
            if announcements:result['announcements']=announcements
            from els_server.domain.periodic_activities import pass_task
            if pass_task(qid):
                from els_server.storage.season_pass import state as pass_state
                result['pass_status']=pass_state(db,self.account_id,q['m_eSeasonPassCategory'],now)
            result['accepted_after']=[row for row in state['active'] if row['id'] in accepted_after]
            if stage_changed:result['stage_changed']=True
            if previous_class is not None:result['previous_class']=previous_class
            if career_refresh:result['career_refresh']=True
            # All responses, including full unit and inventory bodies, must be
            # encodable before SQL commit. No stale receipt inventory deltas.
            if erp_scope.scoped(qid):erp_scope.before_action(db,uid,self.account_id,kind,self.account_source_guard,qid=qid)
            if skipping:skip_guard(db)
            if qid==35630:guild_action_guard(self,db,kind,request)
            if qid==52700:collection_before_action(db,uid,self.account_id,kind,self.account_source_guard)
            if qid==26770:housing_before_action(db,uid,self.account_id,kind,self.account_source_guard)
            if guild_contains(qid):guild_after_action(self,db,qid,operation_id,kind,now)
            if mentor_contains(qid):mentor_tasks.after_action(self,db,qid,operation_id,kind,now)
            with clock_stage('quest_action_response'):
                result['events']=encode(result)
            from els_server.domain.periodic_activities import contains as periodic_contains
            if wedding_weekly(qid)or qid==54620 or periodic_contains(qid):
                from els_server.protocol.protocol_codec import encode_event
                for event in result['events']:encode_event(event)
                self.account_source_guard(db)
            if mentor_contains(qid):
                from els_server.protocol.protocol_codec import encode_event
                for event in result['events']:encode_event(event)
                mentor_tasks.actor(self,db,qid,kind)
            if guild_contains(qid):
                from els_server.protocol.protocol_codec import encode_event
                for event in result['events']:encode_event(event)
                self.account_source_guard(db)
            if photo_scoped:photo_guard(db)
            if qid in range(169600,169605):self.account_source_guard(db)
            if qid==26770:housing_before_action(db,uid,self.account_id,kind,self.account_source_guard)
            if qid==35630:
                from els_server.protocol.protocol_codec import encode_event
                for event in result['events']:encode_event(event)
                guild_action_guard(self,db,kind,request)
            if qid==52700:collection_before_action(db,uid,self.account_id,kind,self.account_source_guard)
            if skipping:skip_guard(db)
            if erp_scope.scoped(qid):erp_scope.before_action(db,uid,self.account_id,kind,self.account_source_guard,qid=qid)
            if not isinstance(result['events'],list) or any(not isinstance(e.payload,bytes) or len(e.payload)>65536 for e in result['events']):raise ValueError('Quest response bound')
            from els_server.protocol.protocol_codec import encode_event
            for event in result['events']:encode_event(event)
            if claim_guard is not None:claim_guard(db)
            return result

    def prepare_clear_progress(self):
        # A shared clear still calculates counts from its actual reward level
        # and rank and commits through the same guarded writer.
        with clock_stage('quest_progress_prepare'),snapshot_connection(self.path) as db:
            db.execute('BEGIN')
            try:
                rows=_prepare_ordinary_progress(db,self.uid,'clear') if schema_ready(db) else {}
            except (ValueError,KeyError,TypeError,sqlite3.Error):
                return None
        return (self.uid,self.account_id,self.path,rows) if rows else None

    def record(self,event_id,event,proof,*,validate=None,prepare=None,transaction=None,progress_view=None):
        if not isinstance(event_id,str) or not 1<=len(event_id)<=200 or not isinstance(proof,bytes) or not proof:raise ValueError('Quest progress evidence')
        if event.get('kind') not in ('kill','clear','stage_clear','visit_town','visit_dungeon') or type(event.get('dungeon')) is not int or type(event.get('level')) is not int:raise ValueError('Quest progress event')
        if event['kind']=='kill' and type(event.get('npc')) is not int:raise ValueError('Quest NPC event')
        if event['kind']=='visit_town' and type(event.get('town')) is not int:raise ValueError('Quest town event')
        digest=hashlib.sha256(proof).hexdigest();raw=json.dumps(event,sort_keys=True)
        roll_proof=progress_proof(self.uid,event_id,proof)
        if transaction is not None and (type(self.account_id) is not int or self.account_id<=0):
            raise ValueError('Quest shared progress requires an account owner')
        projected={}
        if (progress_view is not None and event['kind']=='clear' and 'tutorial_quest' not in event
                and progress_view[:3]==(self.uid,self.account_id,self.path)):
            projected={row:(view,None) for row,view in progress_view[3].items()}
        if (transaction is None and validate is None and prepare is None
                and not projected and event['kind'] in ('kill','clear','stage_clear')):
            probe='quest_kill_replay_probe' if event['kind']=='kill' else 'quest_clear_replay_probe'
            with clock_stage(probe),snapshot_connection(self.path) as db:
                db.execute('BEGIN')
                if schema_ready(db):
                    old=db.execute(_PROGRESS_RECEIPT,(self.uid,event_id)).fetchone()
                    if old is not None:
                        load_character(db,self.uid,self.account_id,identity_only=True)
                        if old!=(digest,raw):raise ValueError('Conflicting quest progress retry')
                        return []
                    if event['kind']!='kill' and 'tutorial_quest' not in event:
                        with clock_stage('quest_progress_prepare'):
                            try:
                                rows=_prepare_ordinary_progress(db,self.uid,event['kind'])
                                projected={row:(view,_event_objective_counts(view,event,roll_proof))
                                           for row,view in rows.items()}
                            except (ValueError,KeyError,TypeError,sqlite3.Error):
                                # The guarded writer preserves the original error and rollback behavior.
                                projected={}
        if (transaction is None and validate is not None and event['kind']=='visit_town'
                and 'tutorial_quest' not in event):
            with snapshot_connection(self.path) as db:
                db.execute('BEGIN')
                # A no-op is complete at this committed snapshot. A real
                # advance or rollover rechecks current rows in the writer.
                if schema_ready(db) and self._record_progress(db,event_id,event,proof,digest,raw,roll_proof,
                        validate,prepare,read_only=True) is not None:
                    return []
        with clock_stage('quest_progress_write'),_progress_connection(self.path,transaction) as db:
            with clock_stage('quest_progress_writer_work'):
                return self._record_progress(db,event_id,event,proof,digest,raw,roll_proof,validate,prepare,
                                             projected=projected)

    def _record_progress(self,db,event_id,event,proof,digest,raw,roll_proof,validate,prepare,*,read_only=False,projected=None):
        identity=load_character(db,self.uid,self.account_id,identity_only=True)
        if not read_only:ensure(db)
        old=db.execute(_PROGRESS_RECEIPT,(self.uid,event_id)).fetchone()
        if validate is not None:validate(db)
        if old:
            if old!=(digest,raw):raise ValueError('Conflicting quest progress retry')
            if read_only:return None
            return prepare([],True) if prepare is not None else []
        from els_server.domain.guild_quests import contains as guild_contains
        from els_server.storage.guild_quests import rollover as guild_rollover,week_is_current
        from els_server.storage.guild_membership_state import snapshot as guild_snapshot
        guild_member=guild_snapshot(db,self.uid,self.account_id)is not None if self.account_id is not None else False
        now=int(time.time())
        if guild_member:
            if read_only:
                if not week_is_current(db,self.uid,now):return None
            else:
                guild_rollover(db,self.uid,now)
        # Progress only consumes active objectives. Inventory and extended
        # character state are read lazily if those objectives require them;
        # completed/item-task projections belong to snapshot/reward paths.
        quest_ids=None;active_rows=erp_scope.active_rows(db,self.uid)
        from els_server.domain.periodic_activities import contains as periodic_contains,pass_task,visible as periodic_visible
        if any(pass_task(q)and not periodic_visible(q,at,now,active=True)for q,at,_,_ in active_rows):
            if read_only:return None
            from els_server.storage.season_pass import restore as restore_pass
            restore_pass(self,db,now);active_rows=erp_scope.active_rows(db,self.uid)
        if 'tutorial_quest'not in event:
            # Only these ordinary objectives consume the accepted event.
            # Preserve every subobjective of a matching mixed task and all
            # scoped source consumers; their original guards still run.
            kinds=_EVENT_OBJECTIVES[event['kind']]
            quest_ids={q for q,at,g,raw in active_rows
                if erp_scope.scoped(q)and not periodic_contains(q)or any(s['m_eClearType']in kinds for s in quest_catalog().objectives(q))}
        # Match the exact owner row, acceptance, generation and saved counters
        # after any rollover. Other owners' commits cannot invalidate this work.
        ready={row[0]:projected[row] for row in active_rows if row in projected} if projected else {}
        with clock_stage('quest_progress_projection'):
            remaining=quest_ids-ready.keys() if ready else quest_ids
            state=_state(db,self.uid,None,now=now,progress_only=True,quest_ids=remaining,
                         active_rows=active_rows,actor_identity=identity)
        if ready:
            with clock_stage('quest_progress_prepared_rows'):
                merged={row['id']:(row,None) for row in state['active']}
                merged.update(ready)
                progress_rows=[merged[q] for q,_,_,_ in active_rows if q in merged]
        else:
            progress_rows=((row,None) for row in state['active'])
        changed=[]
        for row,counts in progress_rows:
            from els_server.domain.mentor_quests import contains as mentor_contains
            if mentor_contains(row['id'])or wedding_weekly(row['id']):continue
            if guild_contains(row['id'])and not guild_member:continue
            if erp_scope.scoped(row['id']) and not erp_scope.progress_allowed(db,self.uid,self.account_id,event_id,event,proof,self.account_source_guard,qid=row['id']):continue
            if counts is None:counts=_event_objective_counts(row,event,roll_proof)
            if counts!=row['objectives']:
                if read_only:return None
                with clock_stage('quest_progress_advance'):
                    erp_scope.update_objectives(db,self.uid,row['id'],counts)
                changed.append(dict(row,objectives=counts))
        from els_server.protocol.quest_messages import progress
        events=[progress(changed)] if changed else []
        if(event['kind'],event['dungeon'],event.get('npc'))==('kill',38300,1367):
            producer=getattr(self.account_source_guard,'mentor_black_gate',None)
            if producer is not None:events+=producer(db,event_id,event,proof)
        if any(guild_contains(row['id'])for row in changed):
            from els_server.protocol.protocol_codec import encode_event
            for response in events:encode_event(response)
            if not callable(self.account_source_guard):raise ValueError('Guild quest producer requires current actor')
            self.account_source_guard(db)
        if any(row['id']==45000 for row in changed):
            from els_server.protocol.protocol_codec import encode_event
            for response in events:encode_event(response)
            erp_scope.before_action(db,self.uid,self.account_id,'progress',self.account_source_guard,qid=45000)
        if any(periodic_contains(row['id'])for row in changed):
            from els_server.protocol.protocol_codec import encode_event
            for response in events:encode_event(response)
            erp_scope._guard(db,self.uid,self.account_id,self.account_source_guard)
        # Passive observations may run before a rejected request. Do not
        # create audit receipts for idle/no-task town or discovery polls.
        if not changed and event['kind'] in ('visit_town','visit_dungeon'):return []
        db.execute('INSERT INTO quest_progress_events VALUES (?,?,?,?)',(self.uid,event_id,digest,raw))
        return prepare(events,False) if prepare is not None else events

from els_server.storage.read_scope import snapshot_connection

from els_server.storage.sqlite_timing import write_transaction
