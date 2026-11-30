"""Explicitly activate signed gameplay rule bundles from the private GM home."""
from base64 import b64decode
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache, wraps
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from types import MappingProxyType

from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pkcs1_15

from els_server.domain import commerce_updates, feature_updates, live_operations, maintenance_updates, operational_updates, service_updates, traffic_updates


_ABI = 10
_MAX_BUNDLE = 65536
_BUNDLE_ID = re.compile(r'[0-9a-f]{64}')
_QUEUED_FIRST_REQUESTS = frozenset({(0x202, 0xaa0)})
_EMPTY_MAP = MappingProxyType({})


@dataclass(frozen=True)
class Rules:
    hot_time: MappingProxyType | None
    queued_first: frozenset
    raid_hp: MappingProxyType
    cinematic_pending: bool = True
    equipment_page_wait_ms: int | None = 4000
    ordinary: MappingProxyType = _EMPTY_MAP
    commerce: commerce_updates.Commerce = commerce_updates.BASELINE
    operations: live_operations.LiveOperations = live_operations.BASELINE
    service: service_updates.ServiceRules = service_updates.BASELINE
    features: feature_updates.FeatureRules = feature_updates.BASELINE
    maintenance: maintenance_updates.MaintenanceRules = maintenance_updates.BASELINE
    traffic: traffic_updates.TrafficRules = traffic_updates.BASELINE
    operational: operational_updates.OperationalRules = operational_updates.BASELINE


_BASELINE = Rules(None, frozenset(), _EMPTY_MAP)
_updates = None
_entry = ContextVar("dungeon_entry_rules", default=None)


def active():
    captured = _entry.get()
    if captured is not None:
        return captured[0]
    return _BASELINE if _updates is None else _updates.rules


def entry_experience_bp():
    captured=_entry.get()
    if captured is not None:return captured[1]
    from els_server.domain.gm_rates import experience_basis_points
    return experience_basis_points()


def pin_entry(function, *, request_kinds=None):
    @wraps(function)
    def entry(*args, **kwargs):
        if request_kinds is not None:
            event = args[2] if len(args) > 2 else kwargs['event']
            if event.event_id != 0x202 or event.kind not in request_kinds:
                return function(*args, **kwargs)
        if _entry.get() is not None:
            return function(*args, **kwargs)
        token = _entry.set((active(),entry_experience_bp()))
        try:
            return function(*args, **kwargs)
        finally:
            _entry.reset(token)
    return entry


@dataclass(frozen=True)
class DungeonProfile:
    dungeon: int
    unlimited: bool
    drop_multiplier_bp: int | None
    clear_bonus_bp: int | None
    audit: operational_updates.AuditLimits = operational_updates.BASELINE.audit


def for_dungeon(dungeon):
    from els_server.domain.hot_time import packaged_policy

    rules = active()
    hot_time = rules.hot_time if rules.hot_time is not None else packaged_policy()
    drop, bonus = rules.ordinary.get(dungeon, (None, None))
    return DungeonProfile(dungeon, hot_time['unlimited_fatigue'], drop, bonus, rules.operational.audit)


def dungeon_profile(session):
    binding = getattr(session, '_hot_dungeon_profile', None)
    if binding is not None and binding[0] == session.reward_run_id and binding[1].dungeon == session.dungeon_id:
        return binding[1]
    return None


def equipment_page_wait():
    milliseconds = active().equipment_page_wait_ms
    return 10 if milliseconds is None else milliseconds / 1000


def _ordinary_overrides(rows):
    if not isinstance(rows, list) or len(rows) > 159:
        raise ValueError('普通副本热更仅接受已登记副本')
    if not rows:
        return _EMPTY_MAP
    from els_server.domain.formal_pve_economy import definition
    from els_server.domain.formal_npc_hp import ordinary_dungeon
    from els_server.domain.ordinary_misc_loot import catalog as misc_catalog

    result = {}
    for row in rows:
        if (not isinstance(row, dict)
                or set(row) != {'dungeon', 'graph_sha256', 'drop_multiplier_bp', 'clear_bonus_bp'}
                or type(row['dungeon']) is not int or row['dungeon'] in result):
            raise ValueError('普通副本热更条目无效')
        dungeon = row['dungeon']
        source = definition(dungeon)
        if (source is None or source.get('special_authority_preserved')
                or dungeon == 120010 or source['graph_sha256'] != row['graph_sha256']
                or not ordinary_dungeon(dungeon)):
            raise ValueError('普通副本热更原生来源不符')
        drop, bonus = row['drop_multiplier_bp'], row['clear_bonus_bp']
        if (drop is None and bonus is None
                or drop is not None and (type(drop) is not int or not 0 <= drop <= 1000000
                                          or not source['additional_clear_drop']
                                          or str(dungeon) not in misc_catalog()['maps'])
                or bonus is not None and (type(bonus) is not int or not 0 <= bonus <= 10000)):
            raise ValueError('普通副本热更数值或掉落来源无效')
        result[dungeon] = (drop, bonus)
    return MappingProxyType(result)


def configure(home):
    global _updates
    _updates = Updates(Path(home) / 'hot-updates')


def controller():
    return _updates


@lru_cache(maxsize=1)
def base_identity():
    from els_server.game_data import DATA_DIR

    digest = sha256()
    for name in ('hot_time.json', 'formal_npc_hp.manifest.json'):
        digest.update(sha256((DATA_DIR.parent / name).read_bytes()).digest())
    staged = (Path(__file__).resolve().parent / 'data/ed_shop_staged_units.json').read_bytes()
    if staged.strip() != b'[]':
        digest.update(sha256(staged).digest())
    return digest.hexdigest()


def _json(raw):
    def object_from_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('热更 JSON 存在重复字段')
        return result

    return json.loads(raw, object_pairs_hook=object_from_pairs)


class Updates:
    def __init__(self, root):
        self.root = root
        self.state_file = root / 'active.json'
        self.lock = Lock()
        self.key = None
        self.rules = _BASELINE
        self.state = dict(base=base_identity(), revision=0, active=None, previous=None,
                          operation_id=None, reason=None)
        key_path = root / 'public.pem'
        if key_path.is_file():
            key = RSA.import_key(key_path.read_bytes())
            if key.has_private() or key.size_in_bits() < 2048:
                raise ValueError('热更信任文件必须是至少 2048 位的 RSA 公钥')
            self.key = key
        if self.state_file.is_file():
            state = _json(self.state_file.read_bytes())
            if not isinstance(state, dict) or set(state) != set(self.state):
                raise ValueError('热更状态格式无效')
            if state['base'] != self.state['base']:
                return  # A new maintenance baseline starts with its packaged rules.
            previous = state['previous']
            if (type(state['revision']) is not int or state['revision'] < 1
                    or previous is not None
                    and (not isinstance(previous, str) or not _BUNDLE_ID.fullmatch(previous))):
                raise ValueError('热更状态版本无效')
            self.rules = _BASELINE if state['active'] is None else self._read(state['active'], restore=True)
            self.state = state

    def _read(self, bundle_id, *, restore=False):
        if self.key is None:
            raise ValueError('未配置发布签名公钥')
        if not isinstance(bundle_id, str) or not _BUNDLE_ID.fullmatch(bundle_id):
            raise ValueError('热更包编号无效')
        try:
            with (self.root / 'bundles' / (bundle_id + '.json')).open('rb') as stream:
                raw = stream.read(_MAX_BUNDLE + 1)
        except FileNotFoundError:
            raise ValueError('服务端未暂存该热更包') from None
        if len(raw) > _MAX_BUNDLE or sha256(raw).hexdigest() != bundle_id:
            raise ValueError('热更包大小或 SHA-256 无效')
        envelope = _json(raw)
        if not isinstance(envelope, dict) or set(envelope) != {'manifest', 'signature'}:
            raise ValueError('热更包封装无效')
        try:
            manifest = b64decode(envelope['manifest'], validate=True)
            signature = b64decode(envelope['signature'], validate=True)
            pkcs1_15.new(self.key).verify(SHA256.new(manifest), signature)
        except (TypeError, ValueError):
            raise ValueError('热更包签名无效') from None
        value = _json(manifest)
        if not isinstance(value, dict) or type(value.get('abi')) is not int or not 1 <= value['abi'] <= _ABI:
            raise ValueError('热更包 ABI 无效')
        fields = {'abi', 'base', 'hot_time', 'queued_first', 'raid_hp'}
        if value['abi'] >= 2:
            fields.update(('cinematic_pending', 'equipment_page_wait_ms', 'ordinary'))
        if value['abi'] >= 3:
            fields.add('commerce')
        if value['abi'] >= 4:
            fields.add('operations')
        if value['abi'] >= 5:
            fields.add('service')
        if value['abi'] >= 6:
            fields.add('features')
        if value['abi'] >= 7:
            fields.add('maintenance')
        if value['abi'] >= 8:
            fields.add('traffic')
        if value['abi'] >= 9:
            fields.add('operational')
        if set(value) != fields or value['base'] != self.state['base']:
            raise ValueError('热更包与服务端规则基线不匹配')
        from els_server.domain import hot_time, formal_npc_hp

        policy = value['hot_time']
        if policy is not None:
            policy = hot_time.validate(policy)
            if value['abi'] == 1 and policy['unlimited_fatigue'] != hot_time.packaged_policy()['unlimited_fatigue']:
                raise ValueError('普通疲劳开关须在维护期切换')
            policy = MappingProxyType(policy)
        requests = value['queued_first']
        if (not isinstance(requests, list)
                or any(not isinstance(row, list) or len(row) != 2
                       or any(type(code) is not int for code in row) for row in requests)):
            raise ValueError('回包顺序规则无效')
        queued_first = frozenset(map(tuple, requests))
        if len(queued_first) != len(requests) or not queued_first <= _QUEUED_FIRST_REQUESTS:
            raise ValueError('回包顺序包含未核准的请求')
        cinematic = value.get('cinematic_pending', _BASELINE.cinematic_pending)
        wait = value.get('equipment_page_wait_ms', _BASELINE.equipment_page_wait_ms)
        if wait is None:
            wait = _BASELINE.equipment_page_wait_ms
        if (type(cinematic) is not bool or type(wait) is not int
                or not (100 <= wait <= 4000 if value['abi'] >= 7 else wait == 4000)):
            raise ValueError('回包判断或写入等待超出已核准范围')
        raid_hp = MappingProxyType(formal_npc_hp.prepare_live_hp(value['raid_hp']))
        commerce = (commerce_updates.compile_commerce(value['commerce'], availability=value['abi'] >= 4,
                                                        listing=value['abi'] >= 10)
                    if value['abi'] >= 3 else commerce_updates.BASELINE)
        operations = (live_operations.compile_operations(value['operations'])
                      if value['abi'] >= 4 else live_operations.BASELINE)
        service = (service_updates.compile_service(value['service'])
                   if value['abi'] >= 5 else service_updates.BASELINE)
        features = (feature_updates.compile_features(value['features'])
                    if value['abi'] >= 6 else feature_updates.BASELINE)
        maintenance = (maintenance_updates.compile_maintenance(value['maintenance'],self.root/'certificates',restore=restore)
                       if value['abi'] >= 7 else maintenance_updates.BASELINE)
        traffic = (traffic_updates.compile_traffic(value['traffic'])
                   if value['abi'] >= 8 else traffic_updates.BASELINE)
        operational = (operational_updates.compile_operational(value['operational'])
                       if value['abi'] >= 9 else operational_updates.BASELINE)
        return Rules(policy, queued_first, raid_hp, cinematic, wait,
                     _ordinary_overrides(value.get('ordinary', [])), commerce, operations, service, features,
                     maintenance, traffic, operational)

    @staticmethod
    def _describe(rules):
        return dict(
            hot_time=None if rules.hot_time is None else dict(rules.hot_time),
            queued_first=sorted(rules.queued_first),
            cinematic_pending=rules.cinematic_pending,
            equipment_page_wait_ms=rules.equipment_page_wait_ms,
            commerce=rules.commerce.snapshot(),
            operations=rules.operations.snapshot(),
            service=rules.service.snapshot(),
            features=rules.features.snapshot(),
            maintenance=rules.maintenance.snapshot(),
            traffic=rules.traffic.snapshot(),
            operational=rules.operational.snapshot(),
            tls_unavailable=sorted(rules.maintenance.tls_routes.keys()-rules.maintenance.tls_contexts.keys()),
            ordinary=[dict(dungeon=dungeon, drop_multiplier_bp=drop, clear_bonus_bp=bonus)
                      for dungeon, (drop, bonus) in sorted(rules.ordinary.items())],
            raid_hp=[dict(dungeon=dungeon, template=template, hp=hp)
                     for (dungeon, template), hp in sorted(rules.raid_hp.items())],
        )

    def _status(self):
        return dict(self.state, enabled=self.key is not None, abi=_ABI,
                    rules=self._describe(self.rules))

    def status(self):
        with self.lock:
            return self._status()

    def preview(self, bundle_id):
        candidate = self._read(bundle_id)
        return dict(bundle_id=bundle_id, current=self.status(), candidate=self._describe(candidate))

    def apply(self, bundle_id, expected_revision, operation_id, reason, *, rollback=False):
        with self.lock:
            if type(expected_revision) is not int or expected_revision != self.state['revision']:
                raise ValueError('热更版本已变化，请读回当前状态')
            if rollback:
                if not self.state['revision']:
                    raise ValueError('没有可回退的热更版本')
                bundle_id = self.state['previous']
            if not rollback and bundle_id is None:
                raise ValueError('应用热更需要已签名的包编号')
            if bundle_id == self.state['active']:
                raise ValueError('这个热更版本已经生效')
            rules = _BASELINE if bundle_id is None else self._read(bundle_id, restore=rollback)
            state = dict(self.state, revision=expected_revision + 1, active=bundle_id,
                         previous=self.state['active'], operation_id=operation_id, reason=reason)
            self._save(state)
            self.rules = rules
            self.state = state
            return self._status()

    def _save(self, state):
        self.root.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf8', newline='\n',
                                    dir=self.root, delete=False) as stream:
                name = Path(stream.name)
                json.dump(state, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            name.replace(self.state_file)
        finally:
            if name is not None:
                name.unlink(missing_ok=True)
