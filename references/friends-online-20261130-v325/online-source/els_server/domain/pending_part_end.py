"""Retain an early native BB until its original committed part is ready.

Never advance a transaction shadow here. Replay through the existing session or
shared-room entry after its caller has committed and adopted the death state.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
import sqlite3
import struct
import time


def _mailbox_fits(member, count, size):
    box = member.mailbox
    with box.lock:
        return (len(box.messages) + len(box.moves) + count <= box.MAX_EVENTS
                and box.bytes + size <= box.MAX_BYTES)


class SettlementDeliveryBusy(ValueError):
    def __init__(self, blockers):
        super().__init__('Settlement recipient mailbox has insufficient space')
        self.blockers = blockers

    def ready(self):
        return all(_mailbox_fits(member, count, size) for member, count, size in self.blockers)


@dataclass
class SettlementDeliveryWait:
    requester: object
    part: int
    binding: tuple
    blocked: SettlementDeliveryBusy
    notice: object | None = None
    retire_client_wait: bool = True
    window_seconds: int = 45

    def awaiting_notice(self):
        if self.notice is None:
            return True
        box = self.requester.mailbox
        with box.lock:
            return any(message is self.notice for message in box.messages)


def require_settlement_delivery_capacity(deliveries):
    blockers = []
    for member, events in deliveries:
        count = len(events)
        size = sum(len(event.payload) for event in events)
        if not _mailbox_fits(member, count, size):
            blockers.append((member, count, size))
    if blockers:
        raise SettlementDeliveryBusy(tuple(blockers))


def _binding(s):
    from els_server.domain.dungeon_equipment_loot_flow import current_lease
    r=s.dungeon_run;a=s.account
    if getattr(s,'_c1_local_application',None) is not None:
        from els_server.domain.dungeon_hp_c1 import _lease
        if not _lease(s):return None
    if (r is None or a.store is None or s.role!='game' or s.client_build!='dx11_260923'
        or s.phase!='dungeon_active' or not s.dungeon_substage_synced
        or s.gate_stage_loading or s.clear_notified or getattr(s,'dungeon_failed',False)
        or getattr(s,'reward_transaction',None) is not None or not current_lease(s)):
        return None
    return (r,a,a.store,str(a.store.path),s.shop_session_id,a.account_id,a.uid,s.reward_run_id,
            r.run_id,r.identity,r.stage,r.part,r.visits)


def _request(s,event):
    return (event.event_id==0x202 and event.kind==0xbb and event.performers in ((),(0,))
            and event.uid==event.target_uid==2**64-1 and event.payload_mode==0
            and s.dungeon_run is not None
            and event.payload==struct.pack('>b',s.dungeon_run.part))


def _solo(s):
    b=_binding(s)
    if b is None:return None
    if (s.reward_run_id!=s.dungeon_run.run_id
        or getattr(s,'dungeon_participants',frozenset((s.account.uid,)))!=frozenset((s.account.uid,))
        or getattr(s,'_normal_fatigue_group_prepared',None) is not None):return None
    app=getattr(s,'application',None)
    if app is not None and app.world.dungeons.room(s) is not None:return None
    return b


def remember(s,event,sequence):
    if not _request(s,event) or s.part_end_notified:return
    b=_solo(s)
    if b is not None:s.pending_native_part_end=(b,event,sequence)


def finish(s,replies):
    pending=getattr(s,'pending_native_part_end',None)
    if pending is None or getattr(s,'reward_transaction',None) is not None:return replies
    if _solo(s)!=pending[0]:
        s.pending_native_part_end=None;return replies
    if not s.part_end_notified:return replies
    s.pending_native_part_end=None
    return replies+s.handle(pending[1],pending[2])


def _shared(dispatcher,r,s):
    from els_server.domain.friends_spawns import _checked_static_generation
    if (r.phase not in ('active','part_end') or s not in r.members
        or dispatcher.room(s) is not r or r.party.get('run') is not r
        or tuple(r.party['members'])!=tuple(r.members)):return None
    b=_binding(s)
    if b is None:return None
    try:generation=_checked_static_generation(dispatcher,r)
    except ValueError:return None
    return (r,tuple(r.members),r.seed,generation,b)


def remember_shared(dispatcher,r,s,event):
    if r.phase!='active' or not _request(s,event):return
    b=_shared(dispatcher,r,s)
    if b is not None:
        if not hasattr(r,'pending_native_part_ends'):r.pending_native_part_ends={}
        r.pending_native_part_ends[s]=(b,event)


def finish_shared(dispatcher,r):
    pending=getattr(r,'pending_native_part_ends',{})
    for s,(binding,event) in tuple(pending.items()):
        del pending[s]
        if _shared(dispatcher,r,s)==binding:
            dispatcher.send(s,dispatcher.end_part(r,s,event))


@dataclass(frozen=True)
class CapacityWait:
    owner: object
    requester: object
    owner_binding: tuple
    requester_binding: tuple
    group: int
    template: int
    temporary_full: bool
    window_seconds: int = field(default=45, compare=False)
    notices: dict = field(default_factory=dict, compare=False)
    receive_group: int | None = None
    owner_notified: bool = False


def offer_capacity_notice(member, notice):
    with member.mailbox.lock:
        if member.released or getattr(member, 'social_overflow', False):
            return True
        return member.mailbox.try_extend((notice,))


def refresh_capacity_window(room, wait):
    room.deadline = time.monotonic() + wait.window_seconds


def mark_capacity_owner_notified(room, wait, member):
    if member is not wait.owner or wait.owner_notified or member.released or getattr(member, 'social_overflow', False):
        return
    room.raid_capacity_wait = replace(wait, owner_notified=True)
    refresh_capacity_window(room, wait)


def flush_capacity_notice(dispatcher, room, member):
    wait = getattr(room, 'raid_capacity_wait', None)
    if wait is None or member not in wait.notices:
        return
    if (_capacity_binding(dispatcher, room, wait.owner) != wait.owner_binding
            or _capacity_binding(dispatcher, room, wait.requester) != wait.requester_binding):
        wait.notices.clear()
        return
    if offer_capacity_notice(member, wait.notices[member]):
        del wait.notices[member]
        mark_capacity_owner_notified(room, wait, member)


def _capacity_binding(dispatcher, room, s, *, admitted_at=None):
    if not s.part_end_notified:
        return None
    if room is not None:
        now = time.monotonic() if admitted_at is None else admitted_at
        if room.phase != 'part_end' or (room.deadline and now >= room.deadline):
            return None
    if s.dungeon_run is None:
        if s.dungeon_id != 30000 or s.gate_stage != 2 or (room is not None and s not in room.members):
            return None
        # El Tree uses the original gate-stage session and no DungeonRun.
        # Bind recovery to the same admitted actors and final stage as its clear.
        from els_server.domain.pve_economy_flow import _binding as ordinary_binding
        try:
            return ordinary_binding((s,) if room is None else room.members, room, 'part_end')
        except ValueError:
            return None
    if room is None:
        return _solo(s)
    return _shared(dispatcher, room, s)


def wait_for_raid_capacity(requester, error, room=None, *, admitted_at=None):
    _wait_for_capacity(requester, error.member, error.__cause__, room, admitted_at=admitted_at)


def wait_for_solo_capacity(s, event, error):
    if _request(s, event):
        return _wait_for_capacity(s, s, error, None)


def _wait_for_capacity(requester, owner, storage_error, room, *, admitted_at=None):
    from els_server.storage.inventory_state import TemporaryInventoryFull
    from els_server.runtime_updates import active

    if getattr(storage_error, 'group', None) is None:
        return
    dispatcher = owner.application.world.dungeons if room is not None else None
    owner_binding = _capacity_binding(dispatcher, room, owner, admitted_at=admitted_at)
    requester_binding = owner_binding if owner is requester else _capacity_binding(
        dispatcher, room, requester, admitted_at=admitted_at)
    if owner_binding is None or requester_binding is None:
        return
    holder = owner if room is None else room
    candidate = CapacityWait(owner, requester, owner_binding, requester_binding, storage_error.group,
                             storage_error.template, isinstance(storage_error, TemporaryInventoryFull),
                             window_seconds=active().service.capacity_wait_seconds)
    previous = getattr(holder, 'raid_capacity_wait', None)
    if previous is None or candidate != replace(previous, receive_group=None, owner_notified=False):
        holder.raid_capacity_wait = candidate
    return True


def raid_capacity_recovery(s, event):
    if (event.performers not in ((), (0,)) or event.uid != event.target_uid
            or event.uid != 2**64-1 or event.payload_mode != 0):
        return None
    app = getattr(s, 'application', None)
    dispatcher = app.world.dungeons if app is not None else None
    room = dispatcher.room(s) if dispatcher is not None else None
    holder = s if room is None else room
    wait = getattr(holder, 'raid_capacity_wait', None)
    if wait is None or wait.owner is not s:
        return None
    if _capacity_binding(dispatcher, room, s) != wait.owner_binding:
        return None
    if (wait.requester is not s
            and _capacity_binding(dispatcher, room, wait.requester) != wait.requester_binding):
        return None
    return holder, wait


@contextmanager
def _retry_delivery(s, event, context):
    from els_server.domain.dungeon_lifecycle import part_end_notice
    from els_server.storage.sqlite_timing import _busy

    holder, wait = context
    requester = wait.requester
    part = requester.dungeon_run.part if requester.dungeon_run is not None else 0
    notice = part_end_notice(part)
    mailbox_lock = nullcontext() if requester is s else requester.mailbox.lock
    with mailbox_lock:
        mailbox = None if requester is s else requester.mailbox
        # Keep the existing connection check through the bag commit. A full
        # mailbox delays only BA, because the client already consumed BC/682.
        if mailbox is not None and (requester.released or getattr(requester, 'social_overflow', False)):
            raise ValueError('Raid capacity recovery requester mailbox is unavailable')
        def retry(updates):
            # BC retired the old waiter. BA invokes the original BB producer.
            if mailbox is None:
                updates.append(notice)
            elif not mailbox.try_extend((notice,)):
                holder.part_end_delivery_wait = SettlementDeliveryWait(
                    requester, part, wait.requester_binding,
                    SettlementDeliveryBusy(((requester, 1, len(notice.payload)),)),
                    retire_client_wait=False, window_seconds=wait.window_seconds)
            if holder is not s:
                # The committed bag change resumes the original part-end handshake.
                refresh_capacity_window(holder, wait)
            del holder.raid_capacity_wait

        def guard(_db):
            current = raid_capacity_recovery(s, event)
            if current is None or current[0] is not holder or current[1] is not wait:
                raise ValueError('Settlement capacity wait changed')

        try:
            yield retry, guard
        except sqlite3.OperationalError as error:
            if not _busy(error):
                raise
            raise ValueError('Settlement capacity recovery writer is busy') from error


def discard_for_raid_capacity(s, event, operation, context):
    from els_server.storage.inventory_actions import discard

    _, wait = context
    with _retry_delivery(s, event, context) as (retry, guard):
        answer, updates, changed = discard(
            s.account.store.path, s.account.uid, event.payload, operation,
            with_updates=True, recovery_group=wait.group, recovery_temporary=wait.temporary_full,
            recovery_receive_group=wait.receive_group, guard=guard)
        if changed is not None:
            template, slot_freed = changed
            if slot_freed or template == wait.template:
                retry(updates)
    return answer, updates


def receive_for_raid_capacity(s, event, context):
    from els_server.storage.inventory_state import InventoryFull

    holder, wait = context
    with _retry_delivery(s, event, context) as (retry, guard):
        try:
            answer, removed = s._receive_temporary_inventory(event, guard=guard)
        except InventoryFull as error:
            # Receive All can be blocked by a different normal bag than the new reward.
            if getattr(holder, 'raid_capacity_wait', None) is wait:
                if holder is not s and error.group not in (wait.group, wait.receive_group):
                    # Give the party time to clear the newly reported bag.
                    refresh_capacity_window(holder, wait)
                holder.raid_capacity_wait = replace(wait, receive_group=error.group)
            raise
        replies = [answer]
        if removed:
            retry(replies)
    return replies
