"""Town and GuildAgit pairing for the original two-seat customization controls."""
from dataclasses import dataclass, replace
from struct import pack, unpack, unpack_from
from time import monotonic

from els_server.domain.equipment_chip_flow import current_lease
from els_server.domain.social_lobby import room_ready
from els_server.protocol.protocol_codec import Event


TOWN = 0x5ce
GUILD = 0x5ef
REQUESTS = {base + step: (base, step, size)
            for base in (TOWN, GUILD)
            for step, size in ((0, 8), (3, 12), (5, 0))}
INVITATION_SECONDS = 12


@dataclass(frozen=True)
class Invitation:
    requester: object
    target: object
    requester_uid: int
    target_uid: int
    scene: tuple[int, int]
    expires: float

    def peer(self, session):
        return self.target if session is self.requester else self.requester

    def stop_notice(self, session):
        uid = self.requester_uid if session is self.requester else self.target_uid
        return Event(0x201, kind=self.scene[0]+7, payload=pack('>Q', uid))


def invitation_reply(base, outcome):
    return Event(0x201, kind=base+1, payload=pack('>ii', 0, outcome))


class TwoSeats:
    def __init__(self, world):
        self.world = world
        self.pending = {}
        self.active = {}

    def scene(self, session):
        if session.client_build != 'dx11_260923' or not current_lease(session):
            return None
        if session.phase == 'town_ready':
            town = session.active_map
            if (session.pending_map == town and self.world.members.get(session) == (1, town)
                    and not getattr(session, 'town_warp_transition', None)
                    and not session.dungeon_return_pending and not session.social_overflow):
                return TOWN, town
        elif session.phase == 'guild_agit_ready' and room_ready(session):
            return GUILD, session.guild_agit['guild']
        return None

    def members(self, session, scene):
        base, key = scene
        candidates = (self.world.towns.get((1, key), ()) if base == TOWN
                      else session.application.playing.values())
        return tuple(peer for peer in candidates if self.scene(peer) == scene)

    def current(self, ticket):
        return (ticket.requester.account.uid == ticket.requester_uid
                and ticket.target.account.uid == ticket.target_uid
                and self.scene(ticket.requester) == self.scene(ticket.target) == ticket.scene)

    @staticmethod
    def forget(registry, ticket):
        del registry[ticket.requester]
        del registry[ticket.target]

    def waiting(self, session):
        ticket = self.pending.get(session)
        if ticket is not None and (monotonic() >= ticket.expires or not self.current(ticket)):
            self.forget(self.pending, ticket)
            return None
        return ticket

    def partner_uid(self, session):
        ticket = self.active.get(session)
        if ticket is None or not self.current(ticket):
            return 0
        return ticket.peer(session).account.uid

    def update_queued_movement(self, ticket, *, linked):
        # Control replies drain before coalesced movement. Update already
        # queued movement at this boundary so it cannot undo the control.
        kind = 0x22e if ticket.scene[0] == TOWN else 0x503
        for observer in self.members(ticket.requester, ticket.scene):
            box = observer.mailbox
            with box.lock:
                for uid, peer_uid in ((ticket.requester_uid, ticket.target_uid),
                                      (ticket.target_uid, ticket.requester_uid)):
                    previous = box.moves.get(uid)
                    if previous is None or previous.kind != kind:
                        continue
                    count, = unpack_from('>I', previous.payload, 24)
                    offset = 29 + 2*count
                    body = previous.payload
                    box.moves[uid] = replace(previous, payload=body[:offset] + pack('>Q', peer_uid if linked else 0)
                                             + body[offset+8:])

    def departure_notice(self, session):
        ticket = self.active.get(session)
        return [ticket.stop_notice(session)] if ticket is not None else []

    def retire(self, session, *, announced=False):
        pending = self.pending.get(session)
        if pending is not None:
            self.forget(self.pending, pending)
            if pending.target is session and self.scene(pending.requester) == pending.scene:
                self.world.send(pending.requester, invitation_reply(pending.scene[0], 3))
        active = self.active.get(session)
        if active is not None:
            self.forget(self.active, active)
            self.update_queued_movement(active, linked=False)
            if not announced:
                notice = active.stop_notice(session)
                for observer in self.members(session, active.scene):
                    if observer is not session:
                        self.world.send(observer, notice)

    def synchronize(self, session):
        ticket = self.active.get(session) or self.pending.get(session)
        if ticket is not None and self.scene(session) != ticket.scene:
            self.retire(session)

    def request(self, session, event, sequence):
        route = REQUESTS.get(event.kind)
        if event.event_id != 0x202 or route is None:
            return None
        base, step, size = route
        scene = self.scene(session)
        if (scene is None or scene[0] != base or len(event.payload) != size
                or event.performers != (0,) or event.uid != 2**64-1 or event.target_uid != event.uid
                or event.payload_mode != 0 or type(sequence) is not int or not 1 <= sequence < 2**32):
            return []
        ticket = self.waiting(session)
        if step == 0:
            uid, = unpack('>Q', event.payload)
            target = next((peer for peer in self.members(session, scene)
                           if peer is not session and peer.account.uid == uid), None)
            if (target is None or ticket is not None or self.waiting(target) is not None
                    or session in self.active or target in self.active):
                return [invitation_reply(base, 3)]
            self.world.send(target, Event(0x201, kind=base+2, payload=pack('>Q', session.account.uid)))
            if target.social_overflow:
                return [invitation_reply(base, 3)]
            ticket = Invitation(session, target, session.account.uid, uid, scene,
                                monotonic()+INVITATION_SECONDS)
            self.pending[session] = self.pending[target] = ticket
            return []
        if step == 3:
            uid, outcome = unpack('>Qi', event.payload)
            if (ticket is None or ticket.target is not session or ticket.requester_uid != uid
                    or outcome not in (1, 2, 3)):
                return []
            self.forget(self.pending, ticket)
            reply = invitation_reply(base, outcome)
            requester = ticket.requester
            if outcome != 1:
                self.world.send(requester, reply)
                return []
            start = Event(0x201, kind=base+4)
            with requester.mailbox.lock:
                if not requester.mailbox.try_extend((reply, start)):
                    requester.social_overflow = True
                    return []
            self.active[requester] = self.active[session] = ticket
            self.update_queued_movement(ticket, linked=True)
            return [start]
        self.retire(session)
        return [Event(0x201, kind=base+6, payload=bytes(4))]
