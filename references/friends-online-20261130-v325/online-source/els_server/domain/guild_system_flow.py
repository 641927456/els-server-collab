"""Native guild window and shared membership commands, on the real session."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
import sqlite3,struct,time
from els_server.protocol.social_messages import Reader
from els_server.protocol.protocol_codec import encode_event
from els_server.protocol import guild_system_messages as wire
from els_server.protocol import guild_membership_profile as profile_wire
from els_server.storage import guild_membership_state as members,guild_system_state as system
from els_server.storage.guild_coin_state import contributions
from els_server.domain import guild_rules as rules
from els_server.domain.guild_initial_profile import profile
from els_server.domain import guild_farm,guild_shop,guild_skills,guild_consumables,guild_fountain,guild_emblems,guild_skins,guild_rename,guild_expedition

KINDS=frozenset((0x279,0x27b,0x27d,0x27f,0x28c,0x28e,0x290,0x292,0x294,0x648,0x6a9,0x6ab,0x84f,0x853,0xac9,0xacd))|guild_farm.KINDS|guild_shop.KINDS|guild_skills.KINDS|guild_consumables.KINDS|guild_fountain.KINDS|guild_emblems.KINDS|guild_skins.KINDS|guild_rename.KINDS|guild_expedition.KINDS
READS=frozenset((0x279,0x27b,0x27f,0x84f,0xacd))|guild_farm.READS|guild_emblems.READS|guild_skills.READS|guild_skins.READS

def capture(s):
    if getattr(s,'guild_agit',None)is not None:
        from els_server.domain.guild_agit_flow import bank_capture
        return bank_capture(s)
    from els_server.domain.housing_access_flow import capture as town
    return town(s)

def _envelope(s,event,sequence):
    if (not s.item_test or s.client_build!='dx11_260923' or event.performers not in((),(0,))
        or event.payload_mode!=0 or event.uid!=2**64-1 or event.target_uid!=2**64-1
        or type(sequence)is not int or not 1<=sequence<2**32):raise ValueError('Guild native envelope')

def _posted(state,owner,now):
    return sum(p['owner']==owner and p['day']==rules.day(now)for p in state['posts'])

def _member_location(peer):
    # Native position values: versus 0, dungeon 1, map name 2, offline -1.
    if peer is None:
        return 0, 0, -1
    if peer.phase in ('pvp_loading', 'pvp_active', 'pvp_reporting', 'pvp_result',
                      'ereda_loading', 'ereda_active', 'ereda_result'):
        return 1, peer.active_map or 0, 0
    if peer.phase in ('dungeon_loading', 'dungeon_active'):
        return 1, peer.dungeon_id, 1
    return 1, peer.active_map or 0, 2


def _roster(db,s,saved,page,view,now):
    if view not in range(4) or view!=3 and page<1:raise ValueError('Guild roster page/type')
    from els_server.domain.friend_flow import online as current_peers
    live=current_peers(s,targets=frozenset(saved['members']))
    coins=contributions(db,saved['id'])
    rows=[]
    for uid,account,name,class_id,level,grade,joined in db.execute('''SELECT m.owner,m.account_id,c.name,c.unit_class,c.level,m.grade,m.joined_at
        FROM native_guild_members m JOIN characters c ON c.uid=m.owner WHERE m.guild_id=? ORDER BY m.grade,m.owner''',(saved['id'],)):
        detail=system.member(saved['system'],uid);peer=live.get(uid)
        if peer is not None and peer.identity['id']!=account:peer=None
        channel,map_id,position=_member_location(peer)
        rows.append(dict(uid=uid,account=account,name=name,class_id=class_id,level=level,grade=grade,channel=channel,
            map=map_id,position=position,login=joined if peer is not None else 0,
            logout=detail['last_login'],greeting=detail['message'],honor=detail['honor'],
            weekly_honor=detail['weekly_honor']if detail['honor_week']==rules.week(now)else 0,
            combat=0,coins=coins.get((uid,account),0)))
    if view==0:rows.sort(key=lambda r:(r['position']==-1,r['grade'],r['uid']))
    pages=max(1,(len(rows)+12)//13)
    online=sum(r['position']!=-1 for r in rows)
    # 3247AB0 supplies no page for view 3. 2407CB0 paginates the returned list.
    if view==3:return wire.roster(1,pages,view,online,rows)
    if page>pages:raise ValueError('Guild roster outside actual pages')
    return wire.roster(page,pages,view,online,rows[(page-1)*13:page*13])

def _command(db,s,event,saved,operation,now,notices):
    if event.kind in guild_expedition.KINDS:return guild_expedition.command(db,s,event,saved,operation,now,notices=notices)
    if event.kind in guild_rename.KINDS:return guild_rename.command(db,s,event,saved,operation,now)
    if event.kind in guild_skins.KINDS:return guild_skins.command(db,s,event,saved,operation,now)
    if event.kind in guild_emblems.KINDS:return guild_emblems.command(db,s,event,saved,operation,now)
    if event.kind in guild_fountain.KINDS:return guild_fountain.command(db,s,event,saved,operation,now)
    if event.kind in guild_skills.KINDS:return guild_skills.command(db,s,event,saved,operation,now)
    if event.kind in guild_shop.KINDS:return guild_shop.command(db,s,event,saved,operation,now)
    if event.kind in guild_farm.KINDS:return guild_farm.command(db,s,event,saved,operation,now)
    state=saved['system'];owner=s.account.uid;r=Reader(event.payload);kind=event.kind;notifications=[]
    if kind==0x279:
        page=r.scalar('I');view=r.scalar('b');r.end()
        return [_roster(db,s,saved,page,view,now)],notifications
    if kind==0x27b:
        r.end();return [wire.menu(10-_posted(state,owner,now))],notifications
    if kind==0x84f:
        r.end();return [wire.join_rules(state['rules'])],notifications
    if kind==0xacd:
        r.end();return [guild_expedition.summary(saved,now)],notifications
    if kind==0x27f:
        page=r.scalar('I');category=r.scalar('B');search=r.scalar('i');r.end()
        if page<1 or category>2 or search not in range(5):raise ValueError('Guild board selection')
        posts=[p for p in reversed(state['posts'])if not p.get('deleted') and category in(0,1) and (category==0 or search==0 or p['category']==search)]
        pages=max(1,(len(posts)+12)//13)
        if page>pages:raise ValueError('Guild board outside actual pages')
        return [wire.posts(page,pages,category,posts[(page-1)*13:page*13])],notifications
    if kind==0x27d:
        category=r.scalar('B');message=r.text(100);r.end()
        if not message.strip()or category not in range(1,5) or _posted(state,owner,now)>=10:raise ValueError('Guild board daily limit/category')
        identity=db.execute('SELECT name,level FROM characters WHERE uid=?',(owner,)).fetchone()
        identity_number=state.get('next_post',1);state['next_post']=identity_number+1
        state['posts'].append(dict(id=identity_number,owner=owner,category=category,grade=saved['grade'],level=identity[1],name=identity[0],
            date=datetime.fromtimestamp(now,timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S'),text=message,day=rules.day(now)))
        answer=[wire.reply(0x27e,struct.pack('>iB',0,10-_posted(state,owner,now)))]
    elif kind==0x6a9:
        identity=r.scalar('Q');r.end()
        post=next((p for p in state['posts']if p['id']==identity and not p.get('deleted')),None)
        if post is None or post['owner']!=owner and saved['grade']not in(1,2):raise ValueError('Guild post deletion authority')
        post['deleted']=True;answer=[wire.result(0x6aa)]
    elif kind==0x28c:
        target=r.scalar('Q');grade=r.scalar('B');r.end()
        row=db.execute('SELECT name FROM characters WHERE uid=?',(target,)).fetchone()
        if row is None:raise ValueError('Guild grade target')
        system.grade(db,saved,target,grade)
        answer=[wire.grade_ack(row[0],grade)]
        notifications.append(wire.notice(1,target,row[0],value=grade))
        if grade==1:notifications.append(wire.notice(1,owner,saved['master_name'],value=2))
    elif kind==0x28e:
        message=r.text(100);r.end()
        if not rules.permission(saved,state,1):raise ValueError('Guild announcement authority')
        db.execute('UPDATE native_guilds SET message=?,revision=revision+1 WHERE id=?',(message,saved['id']))
        answer=[wire.result(0x28f)];notifications.append(wire.notice(8,owner,message=message))
    elif kind==0x290:
        target=r.scalar('Q');kicked=r.scalar('B');r.end()
        if kicked not in(0,1)or bool(kicked)!=(target!=owner):raise ValueError('Guild leave selector')
        if not kicked and getattr(s,'guild_agit',None)is not None:raise ValueError('Return from GuildAgit before leaving membership')
        row=db.execute('SELECT name FROM characters WHERE uid=?',(target,)).fetchone()
        if row is None:raise ValueError('Guild leave target')
        state=system.leave(db,saved,target,operation,now)
        answer=[wire.leave_ack(target,bool(kicked))]
        notifications.append(wire.notice(2,target,row[0]))
        if kicked:notifications.append(wire.notice(7,target,row[0]))
    elif kind==0x292:
        target=r.scalar('Q');message=r.text(100);r.end()
        if target!=owner:raise ValueError('Guild greeting owner')
        system.member(state,owner)['message']=message
        answer=[wire.greeting_ack(not message)];notifications.append(wire.notice(5,owner,message=message))
    elif kind==0x648:
        # 3129660 sends the member's start-in-agit preference on leaving play.
        enabled=r.scalar('B');r.end()
        if enabled not in (0,1):raise ValueError('GuildAgit start preference')
        system.member(state,owner)['start_in_agit']=bool(enabled)
        answer=[]
    elif kind==0xac9:
        message=r.text(100);r.end()
        if not rules.permission(saved,state,1):raise ValueError('Guild notice authority')
        state['announcement']=message;state['announcement_author']=owner
        answer=[wire.reply(0xaca,bytes(4)+wire.text(message)+struct.pack('>Q',owner))]
        notifications=[wire.reply(0xacb,wire.text(message)+struct.pack('>Q',owner))]
    elif kind==0x853:
        message=r.text(100);r.end()
        if saved['grade']not in(1,2):raise ValueError('Guild application rules authority')
        state['rules']=message;answer=[wire.reply(0x854,bytes(4)+wire.text(message))]
    elif kind==0x6ab:
        if saved['grade']!=1:raise ValueError('Only actual master configures guild authorities')
        if r.scalar('I')!=6:raise ValueError('Complete six-rank authority map required')
        authorities={};names={}
        for _ in range(6):
            grade=r.scalar('B');flags=[r.scalar('B')for _ in range(4)];count=r.scalar('B');name=r.text()
            honor=r.scalar('i');maximum=r.scalar('i')
            if(grade not in range(1,7)or str(grade)in authorities or any(f not in(0,1)for f in flags)
                or not 0<=count<=rules.calls('SetGuildBankWithdrawalCountLimit')[0][0]
                or not 0<=honor<=rules.calls('SetGuildBankWithdrawalReqHonorPointLimit')[0][0]
                or not 0<=maximum<=20000 or grade==1 and flags!=[1,1,1,1]):raise ValueError('Guild authority fields')
            authorities[str(grade)]=[*map(bool,flags),count,honor,maximum];names[str(grade)]=name
        r.end();state['authorities']=authorities;state['grade_names']=names
        from els_server.domain.guild_bank_rules import permissions_wire,permission_rows
        answer=[wire.reply(0x6ac,bytes(4)+permissions_wire(permission_rows(state)))]
        notifications=[profile_wire.full_notification(profile(saved,db=db,now=now))]
    elif kind==0x294:
        r.end()
        if saved['grade']!=1 or saved['members']!=(owner,)or s.phase!='town_ready':raise ValueError('Guild disband requires sole master in normal town')
        guild_expedition.depart(db,saved,owner,now)
        from els_server.storage.guild_quests import depart as abandon_tasks
        abandon_tasks(db,owner)
        # Native disband confirmation permanently deletes the guild. Personal
        # inventory, awarded mail and immutable inventory receipts stay owned.
        for table in('native_guild_bank_items_v1','native_guild_bank_transfers_v1','native_guild_bank_history_v1',
            'native_guild_bank_expansions_v1','native_guild_coin_donations_v1','native_guild_coin_v1',
            'native_guild_name_requests_v2','native_guild_currency_entries_v2','native_guild_system_v2','native_guild_invitations','native_guild_applications_v2','native_guild_members'):
            if system.exists(db,table):db.execute('DELETE FROM '+table+' WHERE guild_id=?',(saved['id'],))
        db.execute('DELETE FROM native_guilds WHERE id=?',(saved['id'],))
        return [wire.result(0x295)]+_quest_reset(db,owner,now),[]
    else:raise ValueError('Guild command is not registered')
    system.write(db,saved['id'],state)
    return answer,notifications

def _failure(kind):
    if kind in guild_expedition.KINDS:return guild_expedition.failure(kind)
    if kind in guild_rename.KINDS:return guild_rename.failure(kind)
    if kind in guild_skins.KINDS:return guild_skins.failure(kind)
    if kind in guild_emblems.KINDS:return guild_emblems.failure(kind)
    if kind in guild_consumables.KINDS:return guild_consumables.acknowledgement(kind, result=1)
    if kind in guild_fountain.KINDS:return guild_fountain.failure(kind)
    if kind in guild_skills.KINDS:return guild_skills.failure(kind)
    if kind in guild_shop.KINDS:return guild_shop.failure(kind)
    if kind in guild_farm.KINDS:return guild_farm.failure(kind)
    if kind==0x279:return wire.roster(1,1,0,0,(),1)
    if kind==0x27b:return wire.menu(0,1)
    if kind==0x27d:return wire.reply(0x27e,struct.pack('>iB',1,0))
    if kind==0x27f:return wire.posts(1,1,0,(),1)
    if kind==0x28c:return wire.grade_ack('',0,1)
    if kind==0x290:return wire.leave_ack(0,False,1)
    if kind==0x292:return wire.greeting_ack(False,1)
    if kind==0x84f:return wire.join_rules('',1)
    if kind==0xac9:return wire.reply(0xaca,struct.pack('>iIQ',1,0,0))
    if kind==0x853:return wire.reply(0x854,struct.pack('>iI',1,0))
    if kind==0xacd:return wire.expedition_summary(0,False,False,False,1)
    if kind==0x6ab:return wire.reply(0x6ac,struct.pack('>iI',1,0))
    return wire.result(kind+1,1)

def _quest_reset(db,owner,now,*,weekly=False,daily=False):
    from els_server.storage.seal_quests import _state,ensure
    from els_server.storage.inventory_state import load_items
    from els_server.protocol.quest_messages import initialization,cancelled,progress
    from els_server.domain import guild_quests
    from els_server.domain.seal_quests import quest_catalog
    ensure(db)
    state=_state(db,owner,load_items(db,owner),now=now)
    current={row['id']for row in state['active']}
    if weekly or daily:
        scope={int(q)for q in guild_quests.catalog()['quests']if weekly and guild_quests.weekly(int(q))}
        if daily and db.execute('SELECT 1 FROM character_quests WHERE owner=? AND quest=?',
                                (owner,guild_quests.ADVENTURERS)).fetchone():
            scope.add(guild_quests.ADVENTURERS)
    else:
        scope={int(q)for q in guild_quests.catalog()['quests']}
    # Current generations may already have been accepted after a boundary.
    # Do not replay a reset over those rows. Native FC withdraws only active
    # quests;2B retains its existing completed/item projection consumers.
    answer=[cancelled(q)for q in sorted(scope-current)]+[initialization(state)]
    if not weekly and not daily:
        joined=[row for row in state['active']if any(sub['m_eClearType']==38 for sub in quest_catalog().objectives(row['id']))]
        if joined:answer.append(progress(joined))
    return answer


def _notifications(db,peer,saved,notes,now):
    result=[]
    kicked={struct.unpack_from('>Q',n.payload,1)[0]for n in notes if n.kind==0x284 and n.payload[0]==7}
    for note in notes:
        if note.kind==0x278:
            own=members.snapshot(db,peer.account.uid,peer.identity['id'])
            if own is None:raise ValueError('Guild profile recipient membership changed')
            result.append(profile_wire.full_notification(profile(own,db=db,now=now)))
        elif note.kind==0x284 and note.payload[0]in(2,7):
            target=struct.unpack_from('>Q',note.payload,1)[0]
            if note.payload[0]==7:
                if target==peer.account.uid:result.append(note)
            elif target!=peer.account.uid or target not in kicked:result.append(note)
            if note.payload[0]==2 and target!=peer.account.uid and peer.phase=='guild_agit_ready':
                departed=next((p for p in peer.application.playing.values()if p.account.uid==target),None)
                context=None if departed is None else getattr(departed,'guild_agit',None)
                if context is not None and context['guild']==saved['id'] and departed.phase=='guild_agit_ready':
                    from els_server.protocol.guild_agit_messages import removed
                    result.append(removed(target))
        else:result.append(note)
    if any(n.kind==0x284 and n.payload[0]in(2,7) and struct.unpack_from('>Q',n.payload,1)[0]==peer.account.uid for n in notes):
        result+=_quest_reset(db,peer.account.uid,now)
    return result


def _skill_page_purchase_retry(db, saved, payload, digest, operation, sequence):
    state = saved['system']
    if (payload not in (b'\x02', b'\x03') or str(payload[0]) not in state['pages']
            or not rules.permission(saved, state, 3) or not system.exists(db, 'native_guild_operations_v2')):
        return None
    # The operation prefix identifies this character's current connection.
    # An earlier receipt for the same target page already paid for it.
    prefix = operation[:operation.rindex(':') + 1]
    previous = db.execute(
        'SELECT operation FROM native_guild_operations_v2 WHERE operation>=? AND operation<? '
        'AND guild_id=? AND owner=? AND kind=0x843 AND request_hash=? '
        'AND CAST(substr(operation, ?) AS INTEGER) < ? ORDER BY rowid DESC LIMIT 1',
        (prefix + '0', prefix + ':', saved['id'], saved['owner'], digest, len(prefix) + 1, sequence)).fetchone()
    return None if previous is None else system.receipt(db, saved['owner'], 0x843, payload, previous[0])[1]


def _harvest_confirmation(db, s, payload, prefix, digest, sequence):
    if s.phase != 'guild_agit_ready' or len(payload) != 4 or not system.exists(db, 'native_guild_operations_v2'):
        return None
    owner = s.account.uid
    from hashlib import sha256
    uproot_digest = sha256(str(owner).encode() + b':' + str(guild_farm.UPROOT).encode() + b':' + payload).hexdigest()
    previous = db.execute(
        'SELECT operation,guild_id,kind FROM native_guild_operations_v2 WHERE owner=? AND operation>=? AND operation<? '
        'AND CAST(substr(operation, ?) AS INTEGER) < ? '
        'AND ((kind=0x803 AND request_hash=?) OR (kind=? AND request_hash=?)) ORDER BY rowid DESC LIMIT 1',
        (owner, prefix + '0', prefix + ':', len(prefix) + 1, sequence, digest, guild_farm.UPROOT, uproot_digest)).fetchone()
    if previous is None or previous[2] != 0x803:
        return None
    saved = members.snapshot(db, owner, s.account.account_id)
    slot, = struct.unpack('>i', payload)
    if saved is None or previous[1] != saved['id'] or not 1 <= slot <= saved['system']['farm_slots']:
        return None
    plot = saved['system']['plots'].get(str(owner), {}).get(str(slot))
    if plot is None or plot['plant']:
        return None
    # Only a still-empty harvest plot can acknowledge the old operation.
    # A new crop or a later uproot closes this native confirmation path.
    return previous[0], system.receipt(db, owner, 0x803, payload, previous[0])[1]


def _watering_confirmation(db, s, payload, prefix, digest, sequence):
    if s.phase != 'guild_agit_ready' or len(payload) != 12 or not system.exists(db, 'native_guild_operations_v2'):
        return None
    owner = s.account.uid
    previous = db.execute(
        'SELECT operation,guild_id,created_at FROM native_guild_operations_v2 WHERE owner=? AND kind=0x801 '
        'AND request_hash=? AND operation>=? AND operation<? '
        'AND CAST(substr(operation, ?) AS INTEGER) < ? ORDER BY rowid DESC LIMIT 1',
        (owner, digest, prefix + '0', prefix + ':', len(prefix) + 1, sequence)).fetchone()
    if previous is None:
        return None
    target, slot = struct.unpack('>Qi', payload)
    saved = members.snapshot(db, owner, s.account.account_id)
    if saved is None or previous[1] != saved['id'] or target not in saved['members']:
        return None
    plot = saved['system']['plots'].get(str(target), {}).get(str(slot))
    if (plot is None or not plot['plant'] or (plot['waterer'], plot['watered']) != (owner, previous[2])
            or guild_farm.lifecycle_states(db, (target,)).get(target, {}).get('finalized_at')):
        return None
    return previous[0], system.receipt(db, owner, 0x801, payload, previous[0])[1]


def handle(s,event,sequence):
    if event.event_id!=0x202 or event.kind not in KINDS:return None
    if event.kind==0xe44 and event.payload[-4:]!=struct.pack('>i',25):return None
    if event.kind==0x219 and not guild_consumables.handles(s,event,sequence):return None
    boxes={};notices=[];farm_refresh={}
    try:
        same,guard=capture(s);_envelope(s,event,sequence)
        path=s.account.store.path;owner=s.account.uid;kind=event.kind
        shop_checkout = kind in guild_shop.KINDS
        harvest = kind == 0x803
        watering = kind == 0x801
        farm_write = kind in guild_farm.KINDS and kind not in guild_farm.READS
        skill_page_purchase = kind == 0x843
        service_use = kind == guild_consumables.SERVICE_USE
        short_confirmation = shop_checkout or service_use or skill_page_purchase
        read_first = short_confirmation or farm_write
        if service_use:
            from els_server.domain.social_lobby import room_ready
            if s.phase != 'guild_agit_ready' or not room_ready(s):
                raise ValueError('Guild service requires ready guild territory')
        prefix=s.shop_session_id+':guild-system:'+str(owner)+':'
        operation=prefix+str(sequence)
        peer_fences={}
        def fence_peers():
            for peer,expected in peer_fences.items():
                current=(peer.account,peer.identity,peer.mailbox,peer.account.uid,peer.identity['id'],peer.shop_session_id,
                    peer.phase,tuple(peer.mailbox.messages),tuple(peer.mailbox.moves.items()),peer.mailbox.bytes)
                if(any(current[i]is not expected[i]for i in range(3))or current[3:]!=expected[3:]
                    or s.application.playing.get(peer.identity['id'])is not peer):raise ValueError('Guild peer lease or mailbox changed')
        # Original farm, checkout, contract and skill-page waits include transport.
        from els_server.domain.service_updates import writer_wait
        timeout = writer_wait('guild_farm') if farm_write else 4 if short_confirmation else 10
        with closing(sqlite3.connect(path,timeout=timeout))as db:
            try:
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('BEGIN' if kind in READS or read_first else 'BEGIN IMMEDIATE')
                digest,old=system.receipt(db,owner,kind,event.payload,operation)
                if (harvest or watering) and old is None:
                    confirmation = (_harvest_confirmation if harvest else _watering_confirmation)(
                        db, s, event.payload, prefix, digest, sequence)
                    if confirmation is not None:
                        operation,old = confirmation
                skill_page_snapshot = None
                if skill_page_purchase and old is None:
                    skill_page_snapshot = members.snapshot(db, owner, s.account.account_id)
                    if skill_page_snapshot is not None:
                        old = _skill_page_purchase_retry(db, skill_page_snapshot, event.payload, digest, operation, sequence)
                if read_first and old is None:
                    # Committed operations need only the current inventory snapshot.
                    # New requests recheck the receipt under the write lock.
                    db.rollback()
                    db.execute('BEGIN IMMEDIATE')
                    digest,old=system.receipt(db,owner,kind,event.payload,operation)
                    skill_page_snapshot = None
                guard(db);members._actor(db,owner,s.account.account_id)
                saved = skill_page_snapshot if skill_page_snapshot is not None else members.snapshot(db, owner, s.account.account_id)
                now=int(time.time())
                if old is None and saved is not None and skill_page_purchase:
                    old = _skill_page_purchase_retry(db, saved, event.payload, digest, operation, sequence)
                if saved is None:
                    own_departure=kind==0x294 or kind==0x290 and event.payload==struct.pack('>QB',owner,0)
                    if old is None or not own_departure:raise ValueError('Guild membership required')
                    # The committed command removed this membership. Recover
                    # its own ACK and rebuild tasks from the current save;
                    # the historical snapshot must not replace newer tasks.
                    ack=next(bytes.fromhex(payload)for k,payload in old[1]['events']if k==kind+1)
                    answer=[wire.reply(kind+1,ack)]+_quest_reset(db,owner,now)
                    notifications=[]
                elif old is not None:
                    if old[0]!=saved['id']:raise ValueError('Guild receipt belongs to another membership')
                    if shop_checkout:
                        answer = guild_shop.replay(db, saved, kind, event.payload, operation, digest, now)
                    elif kind in guild_farm.KINDS:
                        answer = guild_farm.replay(db, saved, kind, event.payload, operation, digest, now)
                        from els_server.storage.guild_quests import replay_progress
                        answer += replay_progress(db, owner, s.account.account_id, operation, now)
                    else:
                        answer = [wire.reply(k, bytes.fromhex(payload)) for k, payload in old[1]['events']]
                    if kind in guild_skills.KINDS:
                        current=guild_skills.replay(db,saved,kind,event.payload,operation,digest,now)
                        if current is not None:answer=current
                        elif kind in (0x843, 0xac6):
                            answer.append(guild_skills.pages_notification(saved['system'], now))
                    if kind in guild_consumables.KINDS:answer=guild_consumables.replay(db,saved,kind,event.payload,operation,digest,now,old[1]['template'])
                    if kind in guild_fountain.KINDS:
                        answer += guild_fountain.updates(db, saved, guild_fountain.rows(saved['system'], now))
                    if kind==0x7dd:
                        coins,_=system.currency(db,saved['id'])
                        answer=[wire.reply(0x7de,struct.pack('>ii',0,coins)),
                                guild_emblems.appearance_snapshot(saved['system'],now)]
                    if kind in guild_expedition.KINDS:answer=guild_expedition.replay(db,saved,kind,operation,digest,now,old[1],stage_number=event.payload[0],notices=notices)
                    if kind in guild_rename.KINDS:answer=guild_rename.replay(db,s,saved,kind,operation,digest,now,old[1])
                    if kind in (0x843, 0x84a):
                        from els_server.protocol.guild_coin_messages import balance_notification
                        answer.append(balance_notification(system.currency(db, saved['id'])[0]))
                    if kind==0x84c:answer=[wire.reply(0x84d,struct.pack('>ii',0,saved['system']['skin']or 623))]
                    if kind in(0x7e3,0x7e5):answer=guild_emblems.replay(db,saved,kind,event.payload,now,old[1])
                    if kind==0x290 and struct.unpack_from('>Q',event.payload)[0]in saved['members']:
                        # The original operation removed this member. Its new
                        # membership must not consume a historical leave ACK.
                        answer=[profile_wire.full_notification(profile(saved,db=db,now=now))]
                    notifications=[]
                else:
                    if kind not in READS:members._schema(db)
                    if kind not in READS:system.record(db,operation,digest,saved['id'],owner,kind,{},now)
                    before_experience=saved['system']['experience']
                    template = None
                    if kind in guild_consumables.KINDS:
                        answer,notifications,template = guild_consumables.command(db,s,event,saved,operation,now)
                    else:
                        answer,notifications = _command(db,s,event,saved,operation,now,notices)
                    from els_server.domain.gameplay_announcements import guild_level
                    notices.extend(guild_level(saved,before_experience))
                    if kind==0x298 and notifications:
                        from els_server.protocol.native_notice_messages import achievement
                        name=db.execute('SELECT name FROM native_guilds WHERE id=?',(saved['id'],)).fetchone()[0]
                        notices.append(achievement(11,saved['name'],name))
                    if kind not in READS:
                        result=dict(events=[(e.kind,e.payload.hex())for e in answer])
                        if template is not None:result['template']=template
                        if result.get('template')in guild_consumables.guild_services.CONTRACTS:
                            buff=guild_consumables.guild_services.CONTRACTS[result['template']][0]
                            result['service']=dict(saved['system']['services'][str(buff)])
                        system.finish(db,operation,result)
                        if result.get('template')in guild_consumables.guild_services.CONTRACTS:
                            notifications.append(guild_consumables.guild_services.ui_notification(db,saved,now))
                own_notifications=[]if saved is None else _notifications(db,s,saved,notifications,now)
                for e in answer+own_notifications:encode_event(e)
                if notifications:
                    from copy import copy
                    from collections import deque
                    from els_server.domain.local_session import SessionOrderError
                    for peer in tuple(s.application.playing.values()):
                        if peer is s or Path(peer.account.store.path).resolve()!=Path(path).resolve():continue
                        # Include removed actors so the native consumer clears their old guild.
                        if peer.account.uid in saved['members']:
                            fence=(peer.account,peer.identity,peer.mailbox,peer.account.uid,peer.identity['id'],peer.shop_session_id,
                                peer.phase,tuple(peer.mailbox.messages),tuple(peer.mailbox.moves.items()),peer.mailbox.bytes)
                            mailbox=peer.mailbox
                            box=copy(mailbox)
                            box.messages=deque(mailbox.messages)
                            box.moves=dict(mailbox.moves)
                            messages = _notifications(db,peer,saved,notifications,now)
                            binding = (fence[0], fence[3], fence[5], saved['id'])
                            include_fertilizer = kind == guild_farm.FERTILIZE
                            if farm_write and not include_fertilizer:
                                pending = getattr(peer, '_guild_farm_refresh', None)
                                if pending and pending[0] is binding[0] and pending[1:4] == binding[1:] and pending[4]:
                                    include_fertilizer = True
                                    messages.append(guild_farm.fertilizer_balance(saved['system']))
                            for message in messages:
                                encode_event(message)
                                try:
                                    box._append(message,None)
                                except SessionOrderError:
                                    if not farm_write or message.kind not in (0x7fc, 0x809):
                                        raise
                                    # Defer the whole farm update for this peer, including
                                    # any fertilizer balance it has yet to receive.
                                    farm_refresh[peer] = (*binding, include_fertilizer)
                                    break
                            else:
                                peer_fences[peer] = fence
                                boxes[peer] = box
                guard(db);fence_peers();db.commit()
            except BaseException:db.rollback();raise
        if (kind in guild_consumables.KINDS or kind in (0x28c,0x290,0x294)
                or (kind in (0x7dd,0x7e5) and old is None)):
            s._guild_timing=None
            for peer in peer_fences:peer._guild_timing=None
        if kind==0x290 and old is None:
            target=struct.unpack_from('>Q',event.payload)[0]
            for peer in peer_fences:
                context=getattr(peer,'guild_agit',None)
                if peer.account.uid==target and context is not None and context['guild']==saved['id']:context['revoked']=operation
        if farm_write:
            for peer in boxes:
                peer._guild_farm_refresh = None
            for peer, refresh in farm_refresh.items():
                peer._guild_farm_refresh = refresh
        if boxes:
            from els_server.domain.friends_spawns import _publish_mailboxes
            _publish_mailboxes(boxes)
        from els_server.domain.gameplay_announcements import publish
        publish(s,notices)
        return answer+own_notifications
    except guild_consumables.GuildConsumableError as error:
        return [guild_consumables.acknowledgement(event.kind, result=error.result)] if same() else []
    except guild_shop.FarmPurchaseError as error:
        return [guild_shop.ack(code=error.result)] if same() else []
    except guild_farm.FertilizerUnavailable:
        return [guild_farm.failure(event.kind, result=2132)] if same() else []
    except (ValueError, sqlite3.Error, UnicodeError, OverflowError) as error:
        if event.kind==0x648 or 'same' not in locals() or not same():return []
        if event.kind==0x803:
            from els_server.storage.inventory_state import InventoryFull
            if isinstance(error, InventoryFull):return [guild_farm.failure(event.kind, result=2124)]
        return [_failure(event.kind)]
