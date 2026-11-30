"""Prospective title progress in the original event/reward transaction."""
from functools import lru_cache
from els_server.storage import titles
from els_server.storage.attendance_archive_guards import has_unreviewed_trigger
from els_server.protocol import title_messages as wire
from els_server.performance import clock_stage

TABLE='title_count_progress'

@lru_cache(maxsize=1)
def rules():
    from els_server.domain.title_count_rules import rules as clears
    from els_server.domain.title_kill_rules import rules as kills
    from els_server.domain.title_condition_rules import rules as extended
    result=(*clears(),*kills(),*extended())
    if len({r.mission for r in result})!=len(result):raise ValueError('Duplicate admitted title mission')
    return result


def _count_rows(db,table,column,subject):
    if subject is None or not titles.exists(db,table):return {}
    result={}
    for mission,submission,count in db.execute(f'SELECT mission,submission,count FROM {table} WHERE {column}=?',(subject,)):
        if type(count)is not int or not 0<=count<=32767:raise ValueError('Invalid persisted title count')
        result[(mission,submission)]=count
    return result


def counts(db,account,uid=None):
    return (_count_rows(db,TABLE,'account_id',account)
            | _count_rows(db,'title_character_count_progress','owner',uid))


def value(rule,objective,current,character=None,owned=()):
    if hasattr(objective,'condition') and character is not None:
        from els_server.domain.title_condition_rules import state_count
        fact=state_count(objective,character,owned)
        if fact is not None:return fact
    return min(objective.target,current.get((rule.mission,objective.submission),0))


def complete(rule,current,character=None,owned=()):
    ordinary=[o for o in rule.objectives if not getattr(o,'force',False)]
    alternatives=[o for o in rule.objectives if getattr(o,'force',False)]
    return (bool(ordinary) and all(value(rule,o,current,character,owned)>=o.target for o in ordinary)
        or any(value(rule,o,current,character,owned)>=o.target for o in alternatives))


def qualified(rule,character,current,all_rules,owned=()):
    if character['level']<rule.level:return False
    if getattr(rule,'unit_type',0) not in (0,character['unit_type']):return False
    if getattr(rule,'unit_class',0) not in (0,character['unit_class']):return False
    return all(p in owned or p in all_rules and complete(all_rules[p],current,character,owned) for p in rule.prerequisites)


def matches(objective,dungeon,seconds):
    return getattr(objective,'kind',8)!=2 and dungeon in objective.maps and (objective.max_seconds is None or seconds is not None and 0<seconds<=objective.max_seconds)


def commit(db,uid,dungeon,now,*,seconds=None,context=None):
    if not db.in_transaction:raise ValueError('Title counts require caller transaction')
    if seconds is not None and (type(seconds)is not int or not 0<=seconds<=2147483647):raise ValueError('Title clear elapsed seconds')
    character=titles.clear_character(db,uid)
    if character is None:return ()
    event=dict(context or {},kind='clear',dungeon=dungeon,seconds=seconds)
    character['title_completed_quests']=titles.completed_for_equipment(db,character['uid'])
    return advance(db,character,now,lambda o:matches(o,dungeon,seconds),event=event)


def _schema(db,account):
    if account:
        db.execute('CREATE TABLE IF NOT EXISTS title_count_progress (account_id INTEGER NOT NULL CHECK(account_id>0),mission INTEGER NOT NULL,submission INTEGER NOT NULL,count INTEGER NOT NULL CHECK(count>=0 AND count<=32767),PRIMARY KEY(account_id,mission,submission))')
    else:
        db.execute('CREATE TABLE IF NOT EXISTS title_character_count_progress (owner INTEGER NOT NULL,mission INTEGER NOT NULL,submission INTEGER NOT NULL,count INTEGER NOT NULL CHECK(count>=0 AND count<=32767),PRIMARY KEY(owner,mission,submission))')


def _weekly(db,rule,objective,character,now):
    limit=getattr(objective,'weekly',0)
    if not limit:return True
    from els_server.storage.raid_economy_state import week_at
    scope='account' if getattr(rule,'account',True) else 'character'
    subject=character['account_id'] if scope=='account' else character['uid']
    week=week_at(now)
    db.execute('CREATE TABLE IF NOT EXISTS title_weekly_counts (scope TEXT NOT NULL,subject INTEGER NOT NULL,mission INTEGER NOT NULL,submission INTEGER NOT NULL,week INTEGER NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(scope,subject,mission,submission,week))')
    key=(scope,subject,rule.mission,objective.submission,week)
    row=db.execute('SELECT count FROM title_weekly_counts WHERE scope=? AND subject=? AND mission=? AND submission=? AND week=?',key).fetchone()
    if row and row[0]>=limit:return False
    db.execute('INSERT INTO title_weekly_counts VALUES (?,?,?,?,?,1) ON CONFLICT(scope,subject,mission,submission,week) DO UPDATE SET count=count+1',key)
    return True


def _bonus_eligible(objective):
    return (not getattr(objective,'ignore_bonus',False)
        and not getattr(objective,'weekly',0) and getattr(objective,'kind',8) in (2,5,6,7,8,17,18,19,31))


def advance(db,character,now,predicate=None,*,event=None):
    if not db.in_transaction:raise ValueError('Title advance requires caller transaction')
    admitted=rules();by_id={r.mission:r for r in admitted}
    with clock_stage('title_count_read'):
        account_counts=_count_rows(db,TABLE,'account_id',character['account_id'])
        character_counts=_count_rows(db,'title_character_count_progress','owner',character['uid'])
        current=account_counts | character_counts
        owned=titles.owned(db,character,now)
        acquired={r['title'] for r in owned}
    from els_server.domain.title_condition_rules import matches as condition_matches
    def matches_event(o):
        if hasattr(o,'condition'):
            return event is not None and condition_matches(o,event)
        return predicate(o) if predicate is not None else False
    active=[]
    # Freeze eligibility before the event; discovering a title cannot reuse
    # that same kill/clear as its first obtain count.
    for rule in admitted:
        if (rule.title and rule.title in acquired) or not qualified(rule,character,current,by_id,acquired):continue
        if getattr(rule,'simultaneous',False) and not all(matches_event(o) for o in rule.objectives):continue
        objectives=tuple(o for o in rule.objectives if matches_event(o)
            and value(rule,o,current,character,acquired)<o.target)
        if objectives or rule.title and complete(rule,current,character,acquired):active.append((rule,objectives))
    if not active:return ()
    from els_server.domain.title_bonus_counts import rate,increment,medal_multipliers
    titles_for_bonus={rule.title for rule,objectives in active if rule.title
                      and any(_bonus_eligible(o) for o in objectives)}
    medals=medal_multipliers(db,character['uid'],now,titles_for_bonus) if titles_for_bonus else {}
    bonus=rate(db,character,now) if titles_for_bonus-medals.keys() else 0
    titles.schema(db);awarded=[]
    for rule,objectives in active:
        account=getattr(rule,'account',True)
        _schema(db,account)
        table=TABLE if account else 'title_character_count_progress'
        column='account_id' if account else 'owner'
        subject=character['account_id'] if account else character['uid']
        for objective in objectives:
            if not _weekly(db,rule,objective,character,now):continue
            key=(rule.mission,objective.submission)
            previous=current.get(key,0)
            step=1
            if rule.title and _bonus_eligible(objective):
                remaining=objective.target-previous
                step=medals[rule.title] if rule.title in medals else increment(remaining,bonus)
            count=min(objective.target,previous+step)
            db.execute(f'INSERT INTO {table} VALUES (?,?,?,?) ON CONFLICT({column},mission,submission) DO UPDATE SET count=excluded.count',(subject,*key,count))
            current[key]=count
            (account_counts if account else character_counts)[key]=count
        if rule.title and complete(rule,current,character,acquired):
            scope,subject=titles.scope(character,rule.title)
            inserted=db.execute('INSERT OR IGNORE INTO title_ownership VALUES (?,?,?,?,?,?)',(scope,subject,rule.title,character['name'],now,0)).rowcount
            if inserted:awarded.append(rule.title)
    with clock_stage('title_count_final_projection'):
        # Custom triggers can change the actor, ownership or other counts.
        # The normal path already has the writer's before and after values.
        triggered=has_unreviewed_trigger(db, include_temp=True)
        if triggered:
            view=titles.snapshot(db,character['uid'],now)
        else:
            view=titles.character_view(db,character,now,owned_rows=None if awarded else owned,
                                       count_progress=account_counts | character_counts)
    with clock_stage('title_count_final_encode'):
        response=wire.initialization(view)
        if not isinstance(response.payload,bytes) or not 1<=len(response.payload)<=65536:raise ValueError('Title count response bounds')
    return tuple(awarded)


def opened(db,character,owned,*,current=None):
    acquired={r['title'] for r in owned}
    if current is None:current=counts(db,character['account_id'],character['uid'])
    admitted=rules();by_id={r.mission:r for r in admitted};result=[]
    for rule in admitted:
        if not rule.title or rule.title in acquired or not qualified(rule,character,current,by_id,acquired):continue
        progress=[]
        for objective in rule.objectives:
            count=value(rule,objective,current,character,acquired)
            progress.append(dict(sub=objective.submission,count=count,done=count>=objective.target))
        result.append(dict(mission=rule.mission,flag=0,progress=progress))
    return result
