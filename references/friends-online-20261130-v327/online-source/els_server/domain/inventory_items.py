"""Experimental native item records, initially the verified local potion reward."""
from els_server.paths import PROJECT_ROOT
import functools,hashlib,json,struct
from pathlib import Path
BASE=PROJECT_ROOT/'analysis/client-6c6b5180'
CLIENT_SHA='6c6b51809aec90f9b717a9e55d679f221315a6296d69da80510e3456423a1709'
from els_server.domain.bag_capacity import LOCAL_BASE as LOCAL_BAG_CAPACITY
LOCAL_MAX_STACK=999
VERIFIED_TEMPLATES={77000:2}  # Native name: 初级体力药水; metadata byte, not a grade.
VERIFIED_TEMPLATES[136055]=0  # Original permanent Berthe trace reset ticket.
TEMPLATE_BAG_GROUPS={77000:6}  # Enum.lua SORT_TYPE.ST_QUICK_SLOT; native flask tab.
TEMPLATE_BAG_GROUPS[136055]=4
TEMPLATE_MAX_STACKS={77000:99}
TEMPLATE_MAX_STACKS[136055]=1  # Native raw stack0 denotes a singleton.
VERIFIED_TEMPLATES[78994]=2  # Original alchemist HP recovery potion.
TEMPLATE_BAG_GROUPS[78994]=6
TEMPLATE_MAX_STACKS[78994]=LOCAL_MAX_STACK
from els_server.domain.mount_racing_items import definitions as _mount_racing_definitions
for _row in _mount_racing_definitions():
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
FASHION_POSITIONS={2:10,8:2,9:4,10:6,11:8,6:0,38:35,
                  48:43,49:44,50:45,51:46,52:47,53:48,54:49,55:50,56:51,57:52,58:53,59:54}
FASHION_EQUIP_SLOTS={}

def fashion_catalog():
 c=json.loads((BASE/'fashion-catalog.json').read_text(encoding='utf8'))
 if c['client_sha256']!=CLIENT_SHA:raise ValueError('Fashion catalog build mismatch')
 for path_key,hash_key in [('catalog_evidence','catalog_sha256'),('body_verification','body_verification_sha256')]:
  if hashlib.sha256((BASE/c[path_key]).read_bytes()).hexdigest()!=c[hash_key]:raise ValueError('Fashion catalog evidence changed')
 proof=json.loads((BASE/c['body_verification']).read_text(encoding='utf8'))
 if proof.get('ok')!=1 or proof.get('consumed')!=304 or not proof.get('fields_match') or proof.get('native_template_id')!=81021 or proof.get('applied_to_game') is not False:raise ValueError('Fashion native body proof mismatch')
 records={r['id']:bytes.fromhex(r['record_hex']) for r in json.loads((BASE/c['catalog_evidence']).read_text(encoding='utf8'))['rows']}
 for t in c['templates']:
  raw=records[t['template']];flags4,flags8=struct.unpack_from('<II',raw,4)
  native_group=27 if flags8&256 else 7
  if not flags4&1 or flags4&32 or t['group']!=native_group or hashlib.sha256(raw).hexdigest()!=t['resource_record_sha256']:raise ValueError('Fashion native classification mismatch')
 return c

for _fashion in fashion_catalog()['templates']:
 VERIFIED_TEMPLATES[_fashion['template']]=_fashion['metadata']
 TEMPLATE_BAG_GROUPS[_fashion['template']]=_fashion['group']
 TEMPLATE_MAX_STACKS[_fashion['template']]=_fashion['max_stack']
 FASHION_EQUIP_SLOTS[_fashion['template']]=FASHION_POSITIONS[_fashion['resource_position_byte']]

def ice_catalog():
 c=json.loads((BASE/'ice-catalog.json').read_text(encoding='utf8'))
 if c['client_sha256']!=CLIENT_SHA:raise ValueError('Ice item build mismatch')
 for path_key,hash_key in [('catalog_evidence','catalog_sha256'),('body_verification','body_sha256')]:
  if hashlib.sha256((BASE/c[path_key]).read_bytes()).hexdigest()!=c[hash_key]:raise ValueError('Ice item evidence changed')
 proof=json.loads((BASE/c['body_verification']).read_text(encoding='utf8'))
 if proof.get('ok')!=1 or proof.get('consumed')!=304 or not proof.get('fields_match') or proof.get('native_template_id')!=800000 or proof.get('applied_to_game') is not False:raise ValueError('Ice item native body mismatch')
 raw=bytes.fromhex(next(x for x in json.loads((BASE/c['catalog_evidence']).read_text(encoding='utf8'))['rows'] if x['id']==800000)['record_hex'])
 f4,f8=struct.unpack_from('<II',raw,4)
 if f4&33 or (f8>>3)&31!=7 or raw[7]&15!=c['metadata'] or c['group']!=4:raise ValueError('Ice item classification mismatch')
 return c

_ice=ice_catalog()
VERIFIED_TEMPLATES[_ice['template']]=_ice['metadata']
TEMPLATE_BAG_GROUPS[_ice['template']]=_ice['group']
TEMPLATE_MAX_STACKS[_ice['template']]=_ice['max_stack']

@functools.lru_cache(maxsize=1)
def native_ice_catalog():
 c=json.loads((BASE/'native-ice-shop-catalog.json').read_text(encoding='utf8'))
 if c['client_sha256']!=CLIENT_SHA:raise ValueError('Native ice catalog build mismatch')
 for s in c['sources']:
  if hashlib.sha256((BASE/s['path']).read_bytes()).hexdigest()!=s['sha256']:raise ValueError('Native ice source changed')
 proof=json.loads((BASE/'native-ice-shop-body-proof.json').read_text(encoding='utf8'))
 if proof['catalog_sha256']!=hashlib.sha256((BASE/'native-ice-shop-catalog.json').read_bytes()).hexdigest() or not proof['all_passed']:raise ValueError('Native ice body proof mismatch')
 return c

for _row in native_ice_catalog()['offers']+native_ice_catalog()['rewards']:
 _raw=bytes.fromhex(_row['record_hex'])
 if len(_raw)!=232 or struct.unpack_from('<I',_raw)[0]!=_row['template'] or _raw[7]&15!=_row['metadata']:raise ValueError('Native catalog record mismatch')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
 if _row['group']==27 and _row.get('resource_position_byte') in FASHION_POSITIONS:
  FASHION_EQUIP_SLOTS[_row['template']]=FASHION_POSITIONS[_row['resource_position_byte']]

@functools.lru_cache(maxsize=1)
def role_ice_catalog():
 path=BASE/'role-ice-catalog.json';c=json.loads(path.read_text(encoding='utf8'))
 if c['client_sha256']!=CLIENT_SHA:raise ValueError('Role ice build mismatch')
 for source in c['sources']:
  if hashlib.sha256((BASE/source['path']).read_bytes()).hexdigest()!=source['sha256']:raise ValueError('Role ice source changed')
 proof=json.loads((BASE/'role-ice-body-proof.json').read_text(encoding='utf8'))
 if proof['catalog_sha256']!=hashlib.sha256(path.read_bytes()).hexdigest() or not proof['all_passed'] or proof['count']!=len(proof['rows']) or proof['count']!=len(c['rewards']):raise ValueError('Role ice native proof mismatch')
 return c

for _row in role_ice_catalog()['rewards']:
 _raw=bytes.fromhex(_row['record_hex'])
 if len(_raw)!=232 or struct.unpack_from('<I',_raw)[0]!=_row['template'] or _raw[7]&15!=_row['metadata']:raise ValueError('Role ice record mismatch')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
 if _row['group']==27 and _row['resource_position_byte'] in FASHION_POSITIONS:
  FASHION_EQUIP_SLOTS[_row['template']]=FASHION_POSITIONS[_row['resource_position_byte']]

@functools.lru_cache(maxsize=1)
def extended_shop_catalog():
 path=BASE/'extended-shop-catalog.json';c=json.loads(path.read_text(encoding='utf8'))
 if c['client_sha256']!=CLIENT_SHA:raise ValueError('Extended shop build mismatch')
 for source in c['sources']:
  if hashlib.sha256((BASE/source['path']).read_bytes()).hexdigest()!=source['sha256']:raise ValueError('Extended shop source changed')
 proof=json.loads((BASE/'extended-shop-body-proof.json').read_text(encoding='utf8'))
 if proof.get('catalog_sha256')!=hashlib.sha256(path.read_bytes()).hexdigest() or proof.get('all_passed') is not True:raise ValueError('Extended shop native proof mismatch')
 evidence={p['template']:p for p in proof['rows']}
 if len(evidence)!=len(c['offers']) or proof.get('count')!=len(c['offers']):raise ValueError('Extended shop proof coverage')
 for row in c['offers']:
  raw=bytes.fromhex(row['record_hex']);p=evidence.get(row['template'],{})
  if len(raw)!=232 or struct.unpack_from('<I',raw)[0]!=row['template'] or raw[7]&15!=row['metadata']:raise ValueError('Extended shop record mismatch')
  if not (p.get('ok')==1 and p.get('consumed')==304 and p.get('fields_match') and p.get('vectors_empty') and p.get('native_template_id')==row['template'] and p.get('native_group')==row['group'] and p.get('applied_to_game') is False):raise ValueError('Extended shop item validation mismatch')
 return c

for _row in extended_shop_catalog()['offers']:
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']])!=(_row['metadata'],_row['group']):raise ValueError('Conflicting extended item classification')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
 if _row['group'] in (7,27) and _row['resource_position_byte'] in FASHION_POSITIONS:
  FASHION_EQUIP_SLOTS[_row['template']]=FASHION_POSITIONS[_row['resource_position_byte']]

from els_server.domain.fashion_bundles import catalog as fashion_bundle_catalog
for _row in fashion_bundle_catalog()['definitions']:
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']])!=(_row['metadata'],_row['group']):raise ValueError('Conflicting bundle item classification')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
 if _row['group'] in (7,27) and _row['resource_position_byte'] in FASHION_POSITIONS:
  FASHION_EQUIP_SLOTS[_row['template']]=FASHION_POSITIONS[_row['resource_position_byte']]

from els_server.domain.shop_additions import catalog as shop_additions_catalog
for _name in ('standalone','ice-common'):
 for _row in shop_additions_catalog(_name)['definitions']:
  if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting supplement item definition')
  VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
  TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
  TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
  if _row['group'] in (7,27) and _row['resource_position_byte'] in FASHION_POSITIONS:
   FASHION_EQUIP_SLOTS[_row['template']]=FASHION_POSITIONS[_row['resource_position_byte']]

from els_server.domain.modern_ice import catalog as modern_ice_catalog
for _row in modern_ice_catalog()['definitions']:
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting modern ice item')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.character_slots import definitions as character_slot_definitions
for _row in character_slot_definitions():
 _t=_row['template']
 if _t in VERIFIED_TEMPLATES:raise ValueError('Duplicate character slot coupon definition')
 VERIFIED_TEMPLATES[_t]=_row['metadata'];TEMPLATE_BAG_GROUPS[_t]=_row['group'];TEMPLATE_MAX_STACKS[_t]=_row['max_stack']

def expansion_inventory_templates():
 """Only enable coupons with native private-body and classification evidence."""
 from els_server.game_data import client_data
 proof=json.loads((PROJECT_ROOT/'els_server/data/expansion_items.json').read_text(encoding='utf8'))
 if proof['client_sha256']!=CLIENT_SHA or proof['enabled_inventory_templates']!=[274160]:raise ValueError('Expansion item evidence scope')
 rows={r['template']:r for r in proof['rows']}
 result=[]
 for template in proof['enabled_inventory_templates']:
  item=client_data().item(template);p=rows[template]
  if hashlib.sha256(item['record']).hexdigest()!=proof['source_record_hashes'][str(template)] or item['item_type']!=7:raise ValueError('Expansion item resource mismatch')
  if not (p['ok']==1 and p['consumed']==304 and p['fields_match'] and p['vectors_empty'] and p['native_template_id']==template and p['native_group']==4 and p['private_data_item']['metadata']==item['metadata'] and p['applied_to_game'] is False):raise ValueError('Expansion item body proof mismatch')
  result.append((template,item['metadata']))
 return result

for _template,_metadata in expansion_inventory_templates():
 VERIFIED_TEMPLATES[_template]=_metadata
 TEMPLATE_BAG_GROUPS[_template]=4
 TEMPLATE_MAX_STACKS[_template]=99

from els_server.domain.equipment_attributes import inventory_definitions
for _row in inventory_definitions():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting attribute inventory template')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.normal_equipment import definitions as normal_equipment_definitions
for _template,_row in normal_equipment_definitions().items():
 if _template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting normal equipment definition')
 VERIFIED_TEMPLATES[_template]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_template]=_row['group']
 TEMPLATE_MAX_STACKS[_template]=_row['max_stack']

from els_server.domain.role_progression import catalog as role_progression_catalog
for _row in role_progression_catalog()['costumes'].values():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']])!=(_row['metadata'],_row['group']):raise ValueError('Conflicting starter costume definition')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
 FASHION_EQUIP_SLOTS[_row['template']]=_row['equip_slot']

from els_server.domain.skill_unlocks import catalog as skill_unlock_catalog
for _row in skill_unlock_catalog()['books'].values():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']])!=(_row['metadata'],_row['group']):raise ValueError('Conflicting skill book classification')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.seal_quests import seal_catalog as seal_quest_catalog
from els_server.domain.region_quests import region_catalog as region_quest_catalog
from els_server.domain.story_quests import story_catalog as story_quest_catalog
from els_server.domain.job_quests import catalog as job_quest_catalog
for _row in seal_quest_catalog()['reward_definitions']+region_quest_catalog().data['reward_definitions']+story_quest_catalog()['reward_definitions']+job_quest_catalog()['reward_definitions']:
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting quest reward classification')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.tutorial_accessory import minime_reward_definition
_minime_reward=minime_reward_definition()
if _minime_reward['template'] in VERIFIED_TEMPLATES:raise ValueError('Conflicting original Minime reward registration')
VERIFIED_TEMPLATES[_minime_reward['template']]=_minime_reward['metadata']
TEMPLATE_BAG_GROUPS[_minime_reward['template']]=_minime_reward['group']
TEMPLATE_MAX_STACKS[_minime_reward['template']]=_minime_reward['max_stack']

from els_server.domain.travel_pass import definition as travel_pass_definition
_pass=travel_pass_definition()
VERIFIED_TEMPLATES[_pass['template']]=_pass['metadata']
TEMPLATE_BAG_GROUPS[_pass['template']]=_pass['group']
TEMPLATE_MAX_STACKS[_pass['template']]=_pass['max_stack']

from els_server.domain.pet_progression import catalog as pet_progression_catalog
for _row in pet_progression_catalog()['definitions']:
 if _row['template'] in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']])!=(_row['metadata'],_row['group']):raise ValueError('Conflicting pet feed classification')
  continue
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.pet_support import catalog as pet_support_catalog, extraction_ticket_definition
for _row in (*pet_support_catalog()['definitions'], extraction_ticket_definition()):
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting pet support classification')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.pet_support import variant_definitions as pet_ticket_variants
for _row in pet_ticket_variants():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting pet ticket variant classification')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.pet_extraction import bound_ticket_definitions
for _t, _metadata, _group, _maximum in bound_ticket_definitions():
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting bound pet extraction ticket')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_metadata,_group,_maximum

@functools.lru_cache(maxsize=1)
def fixture():
 c=json.loads((BASE/'item-body-candidate.json').read_text(encoding='utf8'))
 p=json.loads((BASE/'private-item-body-verification.json').read_text(encoding='utf8'))
 if c['client_sha256']!=CLIENT_SHA or c['reader']!='0xd9a550' or p.get('ok')!=1 or p.get('size')!=304 or p.get('consumed')!=304 or p.get('fields_match') is not True or p.get('native_template_id')!=77000 or p.get('native_name')!='初级体力药水' or p.get('applied_to_game') is not False:raise ValueError('Native item fixture verification mismatch')
 if hashlib.sha256((BASE/'decompiled/0xd9a550.c').read_bytes()).hexdigest()!=c['source_sha256']:raise ValueError('Reviewed item reader changed')
 return c

from els_server.domain.repair_pass import definition as repair_pass_definition
_pass=repair_pass_definition()
VERIFIED_TEMPLATES[_pass['template']]=_pass['metadata']
TEMPLATE_BAG_GROUPS[_pass['template']]=_pass['group']
TEMPLATE_MAX_STACKS[_pass['template']]=_pass['max_stack']
from els_server.domain.decomposition_rules import reward_definition as decomposition_reward_definition
_mirror_crystal=decomposition_reward_definition(136230)
VERIFIED_TEMPLATES[136230],TEMPLATE_BAG_GROUPS[136230],TEMPLATE_MAX_STACKS[136230]=(
 _mirror_crystal['metadata'],_mirror_crystal['group'],_mirror_crystal['max_stack'])
from els_server.domain.atma_accessories import catalog as atma_accessory_catalog
for _row in atma_accessory_catalog()['readers']:
 _t=_row['template'];_expected=tuple(_row[k]for k in ('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Atma accessory reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected
_crystal=decomposition_reward_definition()
VERIFIED_TEMPLATES[_crystal['template']]=_crystal['metadata']
TEMPLATE_BAG_GROUPS[_crystal['template']]=_crystal['group']
TEMPLATE_MAX_STACKS[_crystal['template']]=_crystal['max_stack']

from els_server.domain.equipment_ui_materials import definitions as equipment_ui_materials
for _material in equipment_ui_materials().values():
 VERIFIED_TEMPLATES[_material['template']]=_material['metadata']
 TEMPLATE_BAG_GROUPS[_material['template']]=_material['group']
 TEMPLATE_MAX_STACKS[_material['template']]=_material['max_stack']
from els_server.domain.identification_ui import catalog as identification_ui_catalog
for _material in identification_ui_catalog()['materials'].values():
 VERIFIED_TEMPLATES[_material['template']]=_material['metadata']
 TEMPLATE_BAG_GROUPS[_material['template']]=_material['group']
 TEMPLATE_MAX_STACKS[_material['template']]=_material['max_stack']

from els_server.domain.fixed_cubes import catalog as fixed_cube_catalog
from els_server.domain.regional_boss_cubes import data as regional_boss_cube_data
for _row in regional_boss_cube_data()['items'].values():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting boss cube item')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
for _cube in fixed_cube_catalog().values():
 if _cube['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_cube['template']],TEMPLATE_BAG_GROUPS[_cube['template']],TEMPLATE_MAX_STACKS[_cube['template']])!=(_cube['metadata'],4,99):raise ValueError('Conflicting fixed cube item')
 VERIFIED_TEMPLATES[_cube['template']]=_cube['metadata']
 TEMPLATE_BAG_GROUPS[_cube['template']]=4
 TEMPLATE_MAX_STACKS[_cube['template']]=99
from els_server.domain.apple_consumables import inventory_definitions as apple_definitions
for _row in apple_definitions():
 if _row['template'] in VERIFIED_TEMPLATES:raise ValueError('Conflicting apple inventory template')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
from els_server.domain.select_cubes import catalog as select_cube_catalog
for _cube in select_cube_catalog().values():
 if _cube['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_cube['template']],TEMPLATE_BAG_GROUPS[_cube['template']],TEMPLATE_MAX_STACKS[_cube['template']])!=(_cube['metadata'],4,_cube['max_stack']):raise ValueError('Conflicting selection cube item')
 VERIFIED_TEMPLATES[_cube['template']]=_cube['metadata']
 TEMPLATE_BAG_GROUPS[_cube['template']]=4
 TEMPLATE_MAX_STACKS[_cube['template']]=_cube['max_stack']
 for _entry in _cube['entries']:
  if 'record_sha256'not in _entry:continue
  _expected=(_entry['metadata'],_entry['group'],_entry['max_stack'])
  if _entry['template']in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_entry['template']],TEMPLATE_BAG_GROUPS[_entry['template']],TEMPLATE_MAX_STACKS[_entry['template']])!=_expected:raise ValueError('Conflicting selection reward source')
  VERIFIED_TEMPLATES[_entry['template']],TEMPLATE_BAG_GROUPS[_entry['template']],TEMPLATE_MAX_STACKS[_entry['template']]=_expected

from els_server.domain.companion_fashion import resolve_slots as companion_fashion_slots
FASHION_EQUIP_SLOTS = companion_fashion_slots(FASHION_EQUIP_SLOTS)

from els_server.domain.advanced_enhancement_materials import catalog as advanced_enhancement_material_catalog
ADVANCED_TIMED_TEMPLATES=frozenset(r['template'] for r in advanced_enhancement_material_catalog()['items'] if r['requires_explicit_deadline'])
for _row in advanced_enhancement_material_catalog()['items']:
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']])!=(_row['metadata'],4):raise ValueError('Conflicting advanced enhancement material')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=4
 TEMPLATE_MAX_STACKS[_row['template']]=99

from els_server.domain.atma_sockets import catalog as atma_socket_catalog
for _row in atma_socket_catalog()['items'].values():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],4,_row['max_stack']):raise ValueError('Conflicting Atma stone')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=4
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.additional_magic_stones import catalog as additional_magic_stone_catalog
for _row in additional_magic_stone_catalog()['items'].values():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],4,_row['max_stack']):raise ValueError('Conflicting additional magic stone')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=4
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.manufacture_rules import inventory_definitions as manufacture_inventory_definitions, inventory_fashion_records, inventory_fashion_position
from els_server.domain.companion_fashion import resolve_slots_from_records
_manufacture_fashion_records=inventory_fashion_records()
for _row in manufacture_inventory_definitions().values():
 if _row['template'] not in VERIFIED_TEMPLATES:
  VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
  TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
  TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
 if _row['group'] in (7,27):
  _position=inventory_fashion_position(_manufacture_fashion_records[_row['template']])
  if _position in FASHION_POSITIONS and _row['template'] not in FASHION_EQUIP_SLOTS:
   FASHION_EQUIP_SLOTS.update(resolve_slots_from_records({_row['template']:FASHION_POSITIONS[_position]}, {_row['template']:_manufacture_fashion_records[_row['template']][0]}))
del _manufacture_fashion_records

from els_server.domain.titles import catalog as title_catalog
for _title_item in title_catalog()['items'].values():
 if _title_item['template'] in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_title_item['template']],TEMPLATE_BAG_GROUPS[_title_item['template']])!=(_title_item['metadata'],4):raise ValueError('Conflicting title item classification')
  continue
 VERIFIED_TEMPLATES[_title_item['template']]=_title_item['metadata']
 TEMPLATE_BAG_GROUPS[_title_item['template']]=4
 TEMPLATE_MAX_STACKS[_title_item['template']]=99
from els_server.domain.artifact_progression import catalog as artifact_catalog,slots as artifact_slots
for _row in artifact_catalog()['definitions']:
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],_row['max_stack']):raise ValueError('Conflicting Artifact inventory definition')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.item_sealing_rules import definitions as item_sealing_definitions
for _stamp in item_sealing_definitions().values():
 if _stamp['template'] in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_stamp['template']],TEMPLATE_BAG_GROUPS[_stamp['template']],TEMPLATE_MAX_STACKS[_stamp['template']])!=(_stamp['metadata'],4,99):raise ValueError('Conflicting original seal stamp definition')
  continue
 VERIFIED_TEMPLATES[_stamp['template']]=_stamp['metadata']
 TEMPLATE_BAG_GROUPS[_stamp['template']]=4
 TEMPLATE_MAX_STACKS[_stamp['template']]=99

from els_server.domain.fashion_singles import definitions as standalone_fashion_definitions
for _row in standalone_fashion_definitions():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],_row['group'],1):raise ValueError('Conflicting standalone fashion definition')
 if _row['template'] in FASHION_EQUIP_SLOTS and FASHION_EQUIP_SLOTS[_row['template']]!=_row['equipment_slot']:raise ValueError('Conflicting standalone fashion slot')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=1
 FASHION_EQUIP_SLOTS[_row['template']]=_row['equipment_slot']

# Native verified source tickets; 99 is the local storage stack policy.
from els_server.domain.event_dungeons import catalog as event_dungeon_catalog
for _key,_row in event_dungeon_catalog()['tickets'].items():
 _template=int(_key);_expected=(_row['metadata'],_row['bag_group'],99)
 if _template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template])!=_expected:raise ValueError('Conflicting event ticket definition')
 VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template]=_expected

# Native permanent entry tickets; no item-use consumer or new source is implied.
from els_server.domain.native_ticket_rules import definitions as permanent_ticket_definitions
for _tickets in permanent_ticket_definitions().values():
 for _template in _tickets:
  _expected=(2,4,1000)
  if _template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template])!=_expected:raise ValueError('Conflicting permanent ticket definition')
  VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template]=_expected

# Original giant extra-entry tickets: retained owned use, no new acquisition.
from els_server.domain.daily_ticket_rules import giant_definitions as _giant_ticket_definitions
for _tickets in _giant_ticket_definitions().values():
 for _template in _tickets:
  _expected=(2,4,300)
  if _template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template])!=_expected:raise ValueError('Conflicting giant ticket reader')
  VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template]=_expected

from els_server.domain.equipment_chip_rules import PASS_CHIP, catalog as _chip_catalog, material as _chip_material, TEMPLATE as _plain_chip
_chip_registration=_chip_catalog()['material']
VERIFIED_TEMPLATES[_chip_registration['template']]=_chip_registration['metadata']
TEMPLATE_BAG_GROUPS[_chip_registration['template']]=_chip_registration['group']
TEMPLATE_MAX_STACKS[_chip_registration['template']]=_chip_registration['max_stack']

from els_server.domain.equipment_chip_reset_items import catalog as _chip_reset_items
for _reset_item in _chip_reset_items()['items'].values():
 _t=_reset_item['template'];_expected=(_reset_item['metadata'],_reset_item['group'],_reset_item['source_max_stack'])
 if _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_expected[:2]:raise ValueError('Conflicting reset ticket registration')
  continue
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.equipment_reforge_rules import catalog as _reforge_catalog
from els_server.game_data import client_data as _late_material_client_data
from hashlib import sha256 as _late_material_sha256
from els_server.domain.atma_temple_reward_flow import TAGS as _atma_temple_tags
for _t,_cap,_digest in (
 (136198,500,'5068a229e2f019c65c9c81fa1af39e9817f5b000fbb16f515f5500e7cefd779e'),
 *((t,1000,digest) for t,digest in _atma_temple_tags.items())):
 _native=_late_material_client_data().item(_t)
 if (_native['metadata'],_native['item_type'],_late_material_sha256(_native['record']).hexdigest())!=(2,7,_digest):
  raise ValueError('Late-region ticket original record')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=2,4,_cap
for _reforge_material in _reforge_catalog()['materials'].values():
 _t=_reforge_material['template']
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=(_reforge_material['metadata'],_reforge_material['group']):raise ValueError('Conflicting finite reforge material')
 if _t in VERIFIED_TEMPLATES:continue
 VERIFIED_TEMPLATES[_t]=_reforge_material['metadata']
 TEMPLATE_BAG_GROUPS[_t]=_reforge_material['group']
 TEMPLATE_MAX_STACKS[_t]=_reforge_material['max_stack']

from els_server.domain.equipment_engrave_rules import material_readers as _engrave_material_readers
for _engrave_material in _engrave_material_readers():
 _t=_engrave_material['template']
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=(_engrave_material['metadata'],_engrave_material['group']):raise ValueError('Conflicting finite engraving material')
 if _t in VERIFIED_TEMPLATES:continue
 VERIFIED_TEMPLATES[_t]=_engrave_material['metadata']
 TEMPLATE_BAG_GROUPS[_t]=_engrave_material['group']
 TEMPLATE_MAX_STACKS[_t]=_engrave_material['max_stack']

# User-local color vouchers: native bag4, one coupon and zero ED per use.
from els_server.domain.exascale_color_inventory import definitions as _color_vouchers
for _row in _color_vouchers():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],4,999):raise ValueError('Conflicting color voucher definition')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=4
 TEMPLATE_MAX_STACKS[_row['template']]=999

# Exact official Essence pouch; original metadata/flags and output cap1000.
from els_server.domain.ep_essence_bag import definitions as _essence_pouch_items
for _row in _essence_pouch_items():
 if _row['template'] in VERIFIED_TEMPLATES:raise ValueError('Conflicting Essence pouch item')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

# Source-qualified manual MP recoveries reuse the common native bag6 reader.
from els_server.domain.consumables import manual_recovery_definitions
for _row in manual_recovery_definitions():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting manual recovery definition')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Four exact permanent EP pet acquisition items; no pet activation producer.
from els_server.domain.ep_pets import definitions as _ep_pet_items
for _row in _ep_pet_items():
 if _row['template'] in VERIFIED_TEMPLATES:raise ValueError('Conflicting EP pet inventory definition')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

# User policy (2026-10-18): raise existing stackable items to at least 999.
# Original catalog evidence stays immutable. Equipment/singletons stay at one;
# native material stacks already above 999 retain their larger limits.
for _template,_source_limit in tuple(TEMPLATE_MAX_STACKS.items()):
 if 1<_source_limit<LOCAL_MAX_STACK:TEMPLATE_MAX_STACKS[_template]=LOCAL_MAX_STACK

# Newly qualified ED coupons keep their native500 cap; existing999 policy above
# remains unchanged for all previously admitted items.
from els_server.domain.equipment_reforge_coupons import definitions as _reforge_coupons
for _row in _reforge_coupons():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting reforge coupon definition')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Saved ordinary accessories use the existing native metadata0 DTO. New sources
# remain separately gated in acquisition_policy; registration never grants items.
from els_server.domain.ordinary_accessories import definitions as ordinary_accessory_definitions
for _row in ordinary_accessory_definitions().values():
 if _row['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_row['template']],TEMPLATE_BAG_GROUPS[_row['template']],TEMPLATE_MAX_STACKS[_row['template']])!=(_row['metadata'],2,1):raise ValueError('Conflicting ordinary accessory definition')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=2
 TEMPLATE_MAX_STACKS[_row['template']]=1

from els_server.domain.resonance import book_definitions as resonance_book_definitions
for _row in resonance_book_definitions():
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.resonance_2026_reset_items import coin_definitions as resonance_coins,source_bytes as resonance_coin_source
for _t,_shape in resonance_coins(resonance_coin_source()).items():
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Conflicting ERP reset coin')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.wardrobe_extensions import catalog as wardrobe_extensions_catalog
for _key,_row in wardrobe_extensions_catalog()['consumables'].items():
 _t=int(_key);_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting wardrobe source classification')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# First plain-red transfer subset: exactly one already-owned ticket instance.
# This is a bounded compatibility limit, not an asserted native stack maximum.
from els_server.domain.equipment_spell_rules import ticket_definitions as _spell_tickets
for _row in _spell_tickets():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting plain red transfer ticket')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.purifier_exchange_rules import inventory_definitions as purifier_inventory_definitions
for _row in purifier_inventory_definitions():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting purifier exchange inventory definition')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Newly admitted old-owned blessed elixirs keep their qualified99 cap, after
# the historical999 compatibility loop; no new global stack rule is inferred.
from els_server.domain.elixir_items import inventory_definitions as elixir_definitions
for _row in elixir_definitions():
 if _row['template'] in VERIFIED_TEMPLATES:raise ValueError('Conflicting elixir inventory template')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

# Only newly admitted723603 keeps its source-qualified99 after old999 policy.
if select_cube_catalog()[723603]['max_stack']!=99:raise ValueError('Elixir box stack source')
TEMPLATE_MAX_STACKS[723603]=99

# One account-once native53520 reward, bounded to one unstacked instance.
# Evidence is static same-client record + reviewed304 codec/private roundtrip,
# deliberately not a fabricated native-execution receipt.
from els_server.domain.erp_support_quest import item_definition as erp_support_item
_erp_support=erp_support_item();_t=_erp_support['template']
if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting ERP support reward')
VERIFIED_TEMPLATES[_t]=_erp_support['metadata'];TEMPLATE_BAG_GROUPS[_t]=_erp_support['group'];TEMPLATE_MAX_STACKS[_t]=_erp_support['max_stack']
from els_server.domain.resonance import page_expansion_definitions
for _template in page_expansion_definitions():
 if _template==_t:continue  # The 53520 reward already supplies this definition.
 if _template in VERIFIED_TEMPLATES:raise ValueError('Conflicting ERP page expansion reader')
 VERIFIED_TEMPLATES[_template]=0
 TEMPLATE_BAG_GROUPS[_template]=4
 TEMPLATE_MAX_STACKS[_template]=1

# Exact19 old-owned singleton Cartridge materials; finite numeric max1 policy.
# Producer eligibility remains governed by its existing acquisition source.
from els_server.domain.cartridge_registration_rules import materials as cartridge_materials
for _row in cartridge_materials():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Cartridge material inventory definition')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Existing119335 is read through a private exact adapter, never a generic new grant.
from els_server.domain.cartridge_selection_box import BOX as cartridge_box_template
if cartridge_box_template in VERIFIED_TEMPLATES or cartridge_box_template in TEMPLATE_BAG_GROUPS or cartridge_box_template in TEMPLATE_MAX_STACKS:raise ValueError("Conflicting private Cartridge box admission")
# These two entries only disable split/merge and retain the known bag mapping.
# No VERIFIED_TEMPLATES entry: even source-flag bypasses cannot create this box.
TEMPLATE_BAG_GROUPS[cartridge_box_template]=4
TEMPLATE_MAX_STACKS[cartridge_box_template]=1

# Existing715036 is a private old-record reader, never a generic grant template.
from els_server.domain.wardrobe_ticket_box import BOX as wardrobe_box_template
if wardrobe_box_template in VERIFIED_TEMPLATES or wardrobe_box_template in TEMPLATE_BAG_GROUPS or wardrobe_box_template in TEMPLATE_MAX_STACKS:raise ValueError("Conflicting existing wardrobe box reader")
# Only disable ordinary split/merge. One is not an asserted native stack cap.
TEMPLATE_BAG_GROUPS[wardrobe_box_template]=4
TEMPLATE_MAX_STACKS[wardrobe_box_template]=1

# Existing ERP potion readers confer no generic grant or merge authority.
from els_server.domain.erp_potions_existing import LEGACY_TEMPLATES as retained_erp_potions,TEMPLATES as existing_erp_potions
for _t in existing_erp_potions:
 if _t in retained_erp_potions and _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS.get(_t),TEMPLATE_MAX_STACKS.get(_t))!=(0,4,1):raise ValueError('Conflicting admitted retained ERP potion')
  continue
 if _t in VERIFIED_TEMPLATES or _t in TEMPLATE_BAG_GROUPS or _t in TEMPLATE_MAX_STACKS:raise ValueError('Conflicting existing ERP potion reader')
 TEMPLATE_BAG_GROUPS[_t]=4
 TEMPLATE_MAX_STACKS[_t]=1  # disable ordinary split/merge; not a native stack cap

from els_server.domain.silver_mirror_catalog import definitions as _mirror_definitions
for _row in _mirror_definitions():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Mirror native item')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.assembly_rules import definitions as _assembly_uniforms
for _row in _assembly_uniforms():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],1)
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting assembly uniform reader')
 if _t in FASHION_EQUIP_SLOTS and FASHION_EQUIP_SLOTS[_t]!=_row['equipment_slot']:raise ValueError('Conflicting assembly uniform slot')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected
 FASHION_EQUIP_SLOTS[_t]=_row['equipment_slot']

from els_server.domain.wisdom_potions import TEMPLATES as existing_wisdom_potions
for _t in existing_wisdom_potions:
 if _t in VERIFIED_TEMPLATES or _t in TEMPLATE_BAG_GROUPS or _t in TEMPLATE_MAX_STACKS:raise ValueError('Conflicting retained wisdom potion reader')
 TEMPLATE_BAG_GROUPS[_t]=4
 TEMPLATE_MAX_STACKS[_t]=1

existing_normal_fatigue_potions=(77200, 77201, 154118, 166610, 168348, 189209, 190393, 190398, 297093, 297761, 710096, 710097, 710098, 710099, 710100, 710101, 710102, 710103, 110004219)
for _t in existing_normal_fatigue_potions:
 if _t!=710098:
  if _t in VERIFIED_TEMPLATES:raise ValueError("Conflicting owned fatigue potion reader")
  TEMPLATE_BAG_GROUPS[_t]=4
  TEMPLATE_MAX_STACKS[_t]=300

# Unchanged SQL-owned legacy consumables only; no generic factories or use.
from els_server.domain.retained_native_consumables import TEMPLATES as existing_native_consumer_holds,definitions as _retained_native_definitions
for _t,_r in _retained_native_definitions().items():
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting retained native consumable reader')
 if _t in TEMPLATE_BAG_GROUPS and TEMPLATE_BAG_GROUPS[_t]!=_r['group']:raise ValueError('Retained native bag conflict')
 TEMPLATE_BAG_GROUPS[_t]=_r['group'];TEMPLATE_MAX_STACKS[_t]=_r['owned_max_stack']

from els_server.domain.weapon_growth import material_readers as _growth_material_readers
for _r in _growth_material_readers():
 _t=_r['template']
 VERIFIED_TEMPLATES[_t]=_r['metadata']
 TEMPLATE_BAG_GROUPS[_t]=_r['group'];TEMPLATE_MAX_STACKS[_t]=_r['max_stack']

from els_server.domain.native_force_catalog import inventory_definitions as _native_force_definitions
for _r in _native_force_definitions():
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting native force inventory definition')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.el_search_collection_tickets import inventory_definitions as _collection_shop_definitions
for _t,_expected in _collection_shop_definitions():
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting collection shop item reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.retained_box_openings import reader_definitions as _retained_box_readers
for _r in _retained_box_readers():
 if _r['template']in VERIFIED_TEMPLATES:raise ValueError('Conflicting retained box output reader')
 VERIFIED_TEMPLATES[_r['template']]=_r['metadata']
 TEMPLATE_BAG_GROUPS[_r['template']]=_r['group'];TEMPLATE_MAX_STACKS[_r['template']]=_r['max_stack']
 if 'fashion_position'in _r:FASHION_EQUIP_SLOTS[_r['template']]=_r['fashion_position']

# Aqua Whistle now has a shared admission consumer, including retained tickets.
from els_server.domain.daily_ticket_rules import aqua_tickets as _aqua_tickets
for _t in _aqua_tickets():
 _expected=(2,4,1000)
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Aqua Whistle ticket definition')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Owner-approved Magic Scroll shop source; retained instances keep their reader.
from els_server.domain.character_custom import scroll_definition as _custom_scroll_definition
_t,_expected=_custom_scroll_definition()
if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting Magic Scroll definition')
VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.character_custom import storefront_books as _custom_storefront_books
for _book, _name, _metadata in _custom_storefront_books():
 _template = _book['book']
 _definition = (_metadata, 4, 1)
 if _template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_template], TEMPLATE_BAG_GROUPS[_template], TEMPLATE_MAX_STACKS[_template]) != _definition:
  raise ValueError('Conflicting custom shop book definition')
 VERIFIED_TEMPLATES[_template], TEMPLATE_BAG_GROUPS[_template], TEMPLATE_MAX_STACKS[_template] = _definition

_REQUIRED_ITEM_FIELDS=frozenset(('uid','template','metadata','count','group','slot'))
from els_server.domain.character_preset_coupons import definitions as preset_coupon_definitions
for _row in preset_coupon_definitions():
 if _row['template']in VERIFIED_TEMPLATES:raise ValueError('Duplicate preset coupon definition')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']
from els_server.domain.pet_capsule import TEMPLATE as PET_CAPSULE, definition as pet_capsule_definition
_capsule=pet_capsule_definition()
if PET_CAPSULE in VERIFIED_TEMPLATES:raise ValueError('Conflicting extracted pet capsule definition')
VERIFIED_TEMPLATES[PET_CAPSULE],TEMPLATE_BAG_GROUPS[PET_CAPSULE],TEMPLATE_MAX_STACKS[PET_CAPSULE]=(
 _capsule['metadata'],_capsule['group'],_capsule['max_stack'])
_OPTIONAL_ITEM_FIELDS=frozenset(('attributes','durability','expires_at','activation_seconds','enhancement','lock_until','option_groups','identified','enhancement_gauge','enhancement_guarantee','sealed','seal_used','artifact_socket_open','chip_tuning','reforge','appearance_template','wardrobe_hanger','dye_colors','appearance_colors','cartridge','pet_capsule'))


from els_server.domain.potion_choice_box import BOXES as existing_potion_choices

class ItemPositionError(ValueError):
    def __init__(self, field):
        super().__init__('Invalid local inventory count/slot')
        self.field = field


def validate_item(item,*,container='inventory'):
 if container not in ('inventory','guild_bank'):raise ValueError('Unknown item container')
 if isinstance(item,dict)and item.get('template')in existing_native_consumer_holds:
  from els_server.domain.retained_native_consumables import _ExistingNativeConsumable,validate_existing
  # Late verified reward registration authorizes ordinary instances. Existing
  # SQL reader objects still retain their unchanged-instance contract.
  if type(item)is _ExistingNativeConsumable or item['template']not in VERIFIED_TEMPLATES:
   return validate_existing(item)
 if isinstance(item,dict)and item.get("template")in existing_potion_choices:
  from els_server.domain.potion_choice_box import _ExistingBox,validate_existing
  # Existing SQL instances keep their unchanged-reader contract. A template
  # registered by the approved reward catalog also admits ordinary new grants.
  if type(item)is _ExistingBox or item['template']not in VERIFIED_TEMPLATES:
   return validate_existing(item)
 if isinstance(item,dict)and item.get("template")in existing_normal_fatigue_potions:
  from els_server.domain.normal_fatigue_rules import _ExistingFatiguePotion,validate_existing
  if type(item)is _ExistingFatiguePotion:return validate_existing(item)
  if item["template"]not in(77200,710096,710097,710098):raise ValueError("Ordinary fatigue requires original owned SQL reader")
 if isinstance(item,dict)and item.get('template')in existing_wisdom_potions:
  from els_server.domain.wisdom_potions import validate_existing
  return validate_existing(item)
 if isinstance(item,dict)and item.get('template')in(135952,135953,135954,135955):
  from els_server.domain.life_potions_existing import _ExistingLifePotion,validate_existing
  if type(item)is _ExistingLifePotion:return validate_existing(item)
  if item['template']!=135953:raise ValueError('Life potion requires owned SQL reader')
 if isinstance(item,dict)and item.get('template')in(715920,718310):
  from els_server.domain.teacher_elixir_boxes import validate_existing
  return validate_existing(item)
 if isinstance(item,dict) and item.get('template')in range(136161,136172):
  from els_server.domain.fish_exchange_erp import _IssuedPotion,validate_issued
  if type(item)is _IssuedPotion:return validate_issued(item)
 if isinstance(item,dict) and item.get('template')in existing_erp_potions:
  from els_server.domain.erp_potions_existing import validate_existing
  # Existing independently admitted singleton factories retain normal validation.
  # Other retained templates still require an unchanged owned SQL reader.
  if item['template']not in retained_erp_potions or item['template']not in VERIFIED_TEMPLATES:
   return validate_existing(item)
 if isinstance(item,dict) and item.get("template")==wardrobe_box_template:
  from els_server.domain.wardrobe_ticket_box import validate_existing_box
  return validate_existing_box(item)
 if isinstance(item,dict) and item.get('template')==cartridge_box_template:
  from els_server.domain.cartridge_selection_box import _ExistingBox,validate_existing_box
  if type(item)is _ExistingBox:return validate_existing_box(item)
 if not isinstance(item,dict) or set(item)-_OPTIONAL_ITEM_FIELDS!=_REQUIRED_ITEM_FIELDS or any(type(item[k]) is not int for k in _REQUIRED_ITEM_FIELDS):raise ValueError('Invalid inventory item fields')
 if not 1<=item['uid']<2**63 or item['template'] not in VERIFIED_TEMPLATES or item['metadata']!=VERIFIED_TEMPLATES[item['template']]:raise ValueError('Invalid inventory item identity/template')
 if item['template'] in ADVANCED_TIMED_TEMPLATES and 'expires_at' not in item:raise ValueError('Timed enhancement material requires explicit expiration')
 from els_server.game_data import client_data
 definition=client_data().item(item['template'])
 if 'activation_seconds'in item:
  from els_server.domain.item_expiration import activation_period
  activation_period(item['activation_seconds'])
  if 'expires_at'in item or definition['item_type']not in(1,2,3)or item['count']!=1:
   raise ValueError('First-use period requires unactivated singleton clothing/accessory')
 if definition['metadata']!=item['metadata']:raise ValueError('Item does not match current client definition')
 equipped=item['group']==9 and item['template'] in FASHION_EQUIP_SLOTS and item['slot']==FASHION_EQUIP_SLOTS[item['template']]
 if item['group']==9 and item['template'] in normal_equipment_definitions():
  from els_server.domain.equipment_requirements import catalog as requirements
  equipped=item['slot']==requirements()[1][definition['equip_position']]
 if item['template'] in ordinary_accessory_definitions():
  from els_server.domain.ordinary_accessories import accepts_equipped
  equipped=accepts_equipped(item)
 if item['group']==24:equipped=item['slot'] in artifact_slots(item['template'])
 if item['group'] in (22,23):
  from els_server.domain.fishing_equipment import accepts_equipped as life_equipped
  equipped=life_equipped(item)
 from els_server.domain.bag_capacity import wire_limit
 bag=item['group']==TEMPLATE_BAG_GROUPS[item['template']] and 0<=item['slot']<wire_limit(item['group'])
 # Read historical quest rewards until their owner's inventory initialization
 # moves the same UID to the furniture bag. New grant plans require group25.
 from els_server.domain.furniture_rules import QUEST_TEMPLATES
 if item['template']in QUEST_TEMPLATES and item['group']==4:
  bag=0<=item['slot']<wire_limit(4)
 maximum=TEMPLATE_MAX_STACKS[item['template']]
 # The native guild warehouse has its own signed-i32 stack count. Equipment
 # remains singleton; ordinary bag readers always retain their template cap.
 if container=='guild_bank'and maximum>1:maximum=2**31-1
 if not 1<=item['count']<=maximum:raise ItemPositionError('count')
 if not (equipped or bag):raise ItemPositionError('slot')
 result=dict(item)
 if item['template']==PET_CAPSULE or 'pet_capsule' in item:
  if item['template']!=PET_CAPSULE:raise ValueError('Extracted pet data requires its original template')
  from els_server.domain.pet_capsule import validate as validate_pet_capsule
  result['pet_capsule']=validate_pet_capsule(item.get('pet_capsule'))
 if 'cartridge'in item:
  from els_server.domain.cartridge_registration_rules import scalar,binding_catalog
  result['cartridge']=scalar(item['cartridge'])
  if result['cartridge']!=[0,0]and(item['template']not in binding_catalog()or item['group']not in(1,9)or item['count']!=1):raise ValueError('Cartridge projected carrier shape')
 if 'dye_colors'in item or 'appearance_colors'in item:
  from els_server.domain.wardrobe_extensions import color_state
  color_state(item)
 if 'appearance_template' in item or 'wardrobe_hanger' in item:
  from els_server.domain.wardrobe import validate_state
  validate_state(item)
 if 'lock_until' in item:
  from els_server.domain.item_locks import validate as validate_lock
  result['lock_until']=validate_lock(item['lock_until'])
 if item['template']==_pass['template'] and 'expires_at' not in item:raise ValueError('Repair pass requires an explicit expiration')
 if 'expires_at' in item:
  from els_server.domain.item_expiration import validate as validate_expiration
  result['expires_at']=validate_expiration(item['expires_at'])
 if 'durability' in item:
  from els_server.domain.equipment_durability import validate as validate_durability
  result['durability']=validate_durability(item['template'],item['durability'])
  if item['count']!=1:raise ValueError('Durable equipment cannot stack')
 if 'enhancement' in item:
  from els_server.domain.equipment_enhancement import validate as validate_enhancement
  result['enhancement']=validate_enhancement(item['template'],item['enhancement'])
  if item['count']!=1:raise ValueError('Enhanced equipment cannot stack')
 if 'attributes' in item:
  from els_server.domain.equipment_attributes import validate_slots
  result['attributes']=validate_slots(item['template'],item['attributes'])
  if item['count']!=1:raise ValueError('Attributed equipment cannot stack')
 if 'option_groups' in item:
  from els_server.domain.sage_sockets import validate as validate_options
  result['option_groups']=validate_options(item['template'],item['option_groups'])
  if item['count']!=1:raise ValueError('Socket equipment cannot stack')
 if _chip_material(item['template']):
  from els_server.domain.equipment_chip_rules import source_options
  if set(item.get('option_groups',{}))!={'1'}:raise ValueError('Chip requires its generated native base options')
  source_options(item['option_groups']['1'])
 if 'chip_tuning' in item:
  from els_server.domain.equipment_chip_rules import state as chip_state
  result['chip_tuning']=chip_state(item['template'],item['chip_tuning'])
  if item['count']!=1:raise ValueError('Chip state cannot stack')
 if 'reforge' in item:
  from els_server.domain.equipment_reforge_rules import state as reforge_state
  result['reforge']=reforge_state(item['template'],item['reforge'])
 from els_server.domain.equipment_reforge_rules import validate_instance as validate_reforge
 validate_reforge(result)
 if 'identified' in item:
  from els_server.domain.identification_ui import LEGACY_PENDING_ACCESSORIES,require_template
  if type(item['identified']) is not bool or item['count']!=1:raise ValueError('Invalid identification flag/count')
  if item['identified'] or item['template'] not in LEGACY_PENDING_ACCESSORIES:
   require_template(item['template'])
  if not item['identified'] and item['template']!=_plain_chip:
   from els_server.domain.artifact_identification import supported,unidentified_values
   values=item.get('option_groups',{}).get('1',[])
   if not (unidentified_values(item['template'],values) if supported(item['template']) else not any(values)):raise ValueError('Invalid unidentified options')
 if 'artifact_socket_open' in item:
  from els_server.domain.artifact_progression import slots as artifact_equipment_slots
  if type(item['artifact_socket_open']) is not bool or not artifact_equipment_slots(item['template']) or item['count']!=1:raise ValueError('Artifact spirit-slot flag')
  result['artifact_socket_open']=item['artifact_socket_open']
 if 'enhancement_gauge' in item or 'enhancement_guarantee' in item:
  from els_server.domain.enhancement_progress import validate as validate_progress
  gauge,points=validate_progress(item)
  if gauge:result['enhancement_gauge']=gauge
  if points:result['enhancement_guarantee']=points
 if 'sealed' in item or 'seal_used' in item:
  from els_server.storage.item_seals import validate as validate_seals
  validate_seals(item.get('sealed',False),item.get('seal_used',0))
  result.update(sealed=item.get('sealed',False),seal_used=item.get('seal_used',0))
 return result
def item_body(item):
 return _item_body(validate_item(item))

def _item_body(item):
 # Internal encoder for the canonical item returned by validate_item.
 from els_server.storage.read_scope import item_body_projection
 # UID and slot are written by the outer inventory record. Group stays in
 # this pure body key because initial-identification projection consumes it.
 wire_key={k:v for k,v in item.items()if k not in('uid','slot')}
 return item_body_projection(item,_encode_item_body,wire_key=wire_key)

@functools.lru_cache(maxsize=1)
def _item_wire_layout():
 c=fixture()
 return bytes.fromhex(c['wire_hex']),tuple((int(f['offset'],0),f['wire_offset'])for f in c['fields'])

def _encode_item_body(item):
 seed,fields=_item_wire_layout();data=bytearray(seed)
 from els_server.domain.character_slots import client_identity
 native_identity=client_identity(item['template'])
 template,metadata=native_identity or (item['template'],item['metadata'])
 if _chip_material(item['template']):
  from els_server.domain.equipment_chip_rules import source_options
  source_options(item.get('option_groups',{}).get('1',[]))
 for off,wire in fields:
  if off==0:struct.pack_into('>I',data,wire,template)
  elif off==4:data[wire]=metadata
  elif off==5:struct.pack_into('>i',data,wire,item['count'])
  elif off==9:
   if 'durability' in item:struct.pack_into('>h',data,wire,item['durability'])
   elif item['template'] in MATERIAL_DURABILITY:
    # Circuits and system chips have no owned wear state. The original
    # client still reads durability from their equipment-shaped instances.
    struct.pack_into('>h',data,wire,MATERIAL_DURABILITY[item['template']])
  elif off==11:data[wire]=item.get('seal_used',0)+(100 if item.get('sealed',False) else 0)
  elif off==12 and 'enhancement' in item:struct.pack_into('>b',data,wire,item['enhancement'])
  elif off==0x3a8 and 'enhancement_gauge' in item:struct.pack_into('>i',data,wire,item['enhancement_gauge'])
  elif off==0x3ac and 'enhancement_guarantee' in item:struct.pack_into('>i',data,wire,item['enhancement_guarantee'])
  elif off==0x34e:
   from els_server.domain.item_expiration import native_period_days
   struct.pack_into('>h',data,wire,native_period_days(item))
  elif off==0x34d:
   if 'identified'in item:data[wire]=0 if item['identified']else 2
   else:
    from els_server.domain.identification_ui import initial_pending
    if initial_pending(item):data[wire]=2
  elif off==0x3a3:
   from els_server.domain.weapon_growth import instance_stage
   struct.pack_into('>i',data,wire,instance_stage(item))
  elif off==0x3a7 and 'artifact_socket_open' in item:data[wire]=int(item['artifact_socket_open'])
  elif 0x3b0<=off<=0x3b3 and 'chip_tuning' in item:data[wire]=item['chip_tuning'][off-0x3b0]
  elif off in (0x397,0x39b,0x39f) and 'reforge' in item:struct.pack_into('>i',data,wire,item['reforge'][(off-0x397)//4])
  elif off==0x370 and 'lock_until' in item:struct.pack_into('>Q',data,wire,item['lock_until'])
  elif off==0x3b4 and 'pet_capsule' in item:
   from els_server.domain.pet_capsule import fields as pet_capsule_fields
   struct.pack_into('>7i',data,wire,*pet_capsule_fields(item['pet_capsule']))
  elif off==0x3ec:struct.pack_into('>ii',data,wire,*item.get('cartridge',[0,0]))
  elif off==0x378:struct.pack_into('>i',data,wire,item.get('appearance_template',0))
  elif off==0x37c:data[wire]=int(item.get('wardrobe_hanger',False))
  elif off in (0x37d,0x389):struct.pack_into('>Iiii',data,wire,3,*item.get('dye_colors'if off==0x37d else'appearance_colors',[0,0,0]))
 if len(data)!=304:raise ValueError('Native item body bound')
 if 'expires_at' in item:
  from els_server.domain.item_expiration import date_string
  pos=next(wire for off,wire in fields if off==0x350);raw=date_string(item['expires_at']).encode('utf-16le')
  if data[pos:pos+4]!=bytes(4):raise ValueError('Native expiry string seed changed')
  data[pos:pos+4]=struct.pack('>I',len(raw))+raw
 # Derive unlocks on each outgoing instance, including old saves and ACKs.
 from els_server.domain.enhancement_unlock import options as unlock_options
 from els_server.domain.equipment_circuit_rules import current_options
 # Container snapshots keep their original receipt bytes until the item moves.
 groups=dict(current_options(item['template'],item.get('option_groups',{})))
 if item['template']==_plain_chip and item.get('identified') is False:groups.pop('1')
 unlocked=unlock_options(item['template'],item.get('enhancement',0))
 if unlocked:groups['3']=unlocked
 if groups:
  pos=next(wire for off,wire in fields if off==0x25)
  if data[pos:pos+136]!=struct.pack('>I',33)+bytes(132):raise ValueError('Native socket array seed changed')
  data[pos:pos+136]=struct.pack('>I',33)+b''.join(struct.pack('>I',len(groups.get(str(n),[])))+b''.join(struct.pack('>i',v) for v in groups.get(str(n),[])) for n in range(33))
 if any(item.get('attributes',())):
  pos=next(wire for off,wire in fields if off==0xd)
  if data[pos:pos+4]!=bytes(4):raise ValueError('Native attribute vector seed changed')
  data[pos:pos+4]=struct.pack('>I4i',4,*item['attributes'])
 return bytes(data)
@functools.lru_cache(maxsize=1)
def _inventory_list_bound():
 # Template classifications and equipment slots are process-static catalogs.
 from els_server.domain.bag_capacity import wire_limit
 from els_server.domain.equipment_requirements import catalog as requirements
 return sum(wire_limit(g) for g in set(TEMPLATE_BAG_GROUPS.values()))+len(set(FASHION_EQUIP_SLOTS.values())|set(requirements()[1].values())|{s for r in ordinary_accessory_definitions().values() for s in r['slots']})

def _checked_items(items):
 if not isinstance(items,list) or len(items)>_inventory_list_bound()+(4 if any(isinstance(i,dict) and i.get('group') in (22,23) for i in items) else 0):raise ValueError('Inventory list bound')
 from els_server.storage.read_scope import item_validation_projection
 checked=[item_validation_projection(i,validate_item) for i in items]
 if len({i['uid'] for i in checked})!=len(checked) or len({(i['group'],i['slot']) for i in checked})!=len(checked):raise ValueError('Duplicate inventory UID/slot')
 return checked

def inventory_payload(items):
 checked=_checked_items(items)
 return struct.pack('>I',len(checked))+b''.join(struct.pack('>QBh',i['uid'],i['group'],i['slot'])+_item_body(i)+b'\0'+bytes(8) for i in sorted(checked,key=lambda v:(v['group'],v['slot'])))

def validate_inventory_wire(items):
    """Check the original inventory record encoder without joining unused bytes."""
    for item in sorted(_checked_items(items),key=lambda v:(v['group'],v['slot'])):
        struct.pack('>QBh',item['uid'],item['group'],item['slot'])
        _item_body(item)


def inventory_restore_map(items):
 """2A/DA3370 +5B1: map<UID, inventory record>, restored without NEW.

 DB3490/DD3980 read the key and DB4F80 record. 1385780 -> 1984840
 inserts with mark-new=false, unlike D9 -> 197DAD0.
 """
 checked=_checked_items(items)
 # Preserve wire checks for worn items too, although this map excludes them.
 bodies={i['uid']:_item_body(i) for i in sorted(checked,key=lambda v:(v['group'],v['slot']))}
 bag=sorted((i for i in checked if i['group'] not in (9,24)),key=lambda i:i['uid'])
 return struct.pack('>I',len(bag))+b''.join(
     struct.pack('>QQBh',i['uid'],i['uid'],i['group'],i['slot'])+
     bodies[i['uid']]+bytes(9) for i in bag)


from els_server.domain.cartridge_exchange_rules import source_definition as cartridge_exchange_source
_cartridge_exchange_source=cartridge_exchange_source();_t=_cartridge_exchange_source["template"]
if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=(2,3,1000):raise ValueError("Conflicting black-fragment reader")
VERIFIED_TEMPLATES[_t]=2;TEMPLATE_BAG_GROUPS[_t]=3;TEMPLATE_MAX_STACKS[_t]=1000


# Current118204 Sturdy Mithril reader only; no source or grant is introduced.
# Same native type6/SORT_TYPE.ST_MATERIAL3 path as deployed701000; record+10
# is the current1000 stack cap, above the existing999 compatibility floor.
from els_server.game_data import client_data as _smith_client_data
_smith_material=_smith_client_data().item(118204)
if (_smith_material['item_type'],_smith_material['metadata'],struct.unpack_from('<I',_smith_material['record'],0x10)[0])!=(6,2,1000) or hashlib.sha256(_smith_material['record']).hexdigest()!='35a2511b9161e41d6675d3111e99b2b4815ec2c898e9362ecb5c0d620de898b1':raise ValueError('Current smith material reader source')
if 118204 in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[118204],TEMPLATE_BAG_GROUPS[118204],TEMPLATE_MAX_STACKS[118204])!=(2,3,1000):raise ValueError('Conflicting current smith material reader')
VERIFIED_TEMPLATES[118204]=2;TEMPLATE_BAG_GROUPS[118204]=3;TEMPLATE_MAX_STACKS[118204]=1000

# Current Flask accumulation rewards only: native type7, bag4, metadata2/cap500.
# Explicit current reward table; does not open another acquisition source.
from els_server.domain.flask_rules import special_inventory_definitions as _flask_bonus_definitions
for _flask_bonus in _flask_bonus_definitions():
 if _flask_bonus['template'] in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_flask_bonus['template']],TEMPLATE_BAG_GROUPS[_flask_bonus['template']],TEMPLATE_MAX_STACKS[_flask_bonus['template']])!=(_flask_bonus['metadata'],_flask_bonus['group'],_flask_bonus['max_stack']):raise ValueError('Conflicting current Flask bonus reader')
 VERIFIED_TEMPLATES[_flask_bonus['template']]=_flask_bonus['metadata']
 TEMPLATE_BAG_GROUPS[_flask_bonus['template']]=_flask_bonus['group']
 TEMPLATE_MAX_STACKS[_flask_bonus['template']]=_flask_bonus['max_stack']


# Finite native material admission; raw stack=0 means one nonstackable item.
# No acquisition channel added; preserve already admitted stack policies.
from els_server.domain.tenebros_rules import catalog as _tenebros_catalog
for _tid, _spec in _tenebros_catalog()["admission"].items():
 _tid=int(_tid)
 if _tid in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_tid],TEMPLATE_BAG_GROUPS[_tid])!=(_spec["metadata"],_spec["group"]):raise ValueError("Tenebros material admission conflict")
  continue
 VERIFIED_TEMPLATES[_tid]=_spec["metadata"]
 TEMPLATE_BAG_GROUPS[_tid]=_spec["group"]
 TEMPLATE_MAX_STACKS[_tid]=max(1,_spec["max_stack"])
# Finite original AccountQuest reward readers. Keep unused712417 singleton;
#710105 retains current native300 after the earlier global compatibility floor.
# No item-use effect, timer, source other than the four exact quests, or old
# saved item migration is introduced here.
from els_server.domain.account_epic_quests import reward_item_definitions as _account_epic_reward_definitions
for _account_epic_reward in _account_epic_reward_definitions():
 _t=_account_epic_reward['template'];_expected=tuple(_account_epic_reward[k] for k in ('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting finite account Epic reward reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Original26750 rewards: unused singleton instances only. Housing use is separate.
for _t,_digest,_flags in ((136034,'4376af863bbe3005333d2e4f2673780bc2a350bbd707fb4cab8ef595902f323d',4198410),(136039,'0567ac6833f56ac2722e347d7b0cd8b2d5d5ed6df70b3f71baaf0c53ea273398',4198402)):
 from els_server.game_data import client_data as _housing_reward_client_data
 _item=_housing_reward_client_data().item(_t)
 if (hashlib.sha256(_item['record']).hexdigest()!=_digest or (_item['item_type'],_item['metadata'],_item['flags4'],_item['flags8'],struct.unpack_from('<I',_item['record'],0x10)[0])!=(7,0,_flags,56,0)):raise ValueError('Original26750 reward item source')
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=(0,4,1):raise ValueError('Conflicting original26750 reward reader')
 VERIFIED_TEMPLATES[_t]=0;TEMPLATE_BAG_GROUPS[_t]=4;TEMPLATE_MAX_STACKS[_t]=1

# Original Ariel housing contracts, kept as distinct singleton instances.
from els_server.domain.housing_contracts import inventory_definitions as _housing_renewal_definitions
for _t,_expected in _housing_renewal_definitions():
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Ariel housing contract reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Original26780 reward only: unused singleton713275, no housing/use state.
from els_server.game_data import client_data as _contract26780_client_data
_contract26780_item=_contract26780_client_data().item(713275)
if (hashlib.sha256(_contract26780_item['record']).hexdigest()!='3e05e84442189cbcd865e68a457cc7774aaa95d15bc45046fd90f23fb89977a1' or (_contract26780_item['item_type'],_contract26780_item['metadata'],_contract26780_item['flags4'],_contract26780_item['flags8'],struct.unpack_from('<I',_contract26780_item['record'],0x10)[0])!=(7,0,4198410,56,0)):raise ValueError('Original26780 reward item source')
if 713275 in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[713275],TEMPLATE_BAG_GROUPS[713275],TEMPLATE_MAX_STACKS[713275])!=(0,4,1):raise ValueError('Conflicting contract26780 reader')
VERIFIED_TEMPLATES[713275]=0;TEMPLATE_BAG_GROUPS[713275]=4;TEMPLATE_MAX_STACKS[713275]=1

# Finite current guild creation license and original35630 reward readers.
# Their acquisition and membership writers require their own qualification.
from els_server.domain.guild_membership_items import definitions as _guild_item_definitions
for _guild_item in _guild_item_definitions():
 _t=_guild_item['template'];_expected=tuple(_guild_item[k] for k in ('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting finite guild item reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected
# Four exact original fishing readers; no source, timer or reward production.
from els_server.domain.fishing_equipment import definition as _life_definition, RODS as _life_rods
for _life_template in (*sorted(_life_rods),135929,135930,135931,135932):
 _life=_life_definition(_life_template);_expected=(_life['metadata'],_life['bag'],1)
 if _life_template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_life_template],TEMPLATE_BAG_GROUPS[_life_template],TEMPLATE_MAX_STACKS[_life_template])!=_expected:raise ValueError('Conflicting original finite fishing reader')
 VERIFIED_TEMPLATES[_life_template],TEMPLATE_BAG_GROUPS[_life_template],TEMPLATE_MAX_STACKS[_life_template]=_expected

# Original held fish and15 exchange outputs only; no fishing/catch producer.
from els_server.domain.fish_exchange_rules import inventory_definitions as _fish_exchange_defs
for _fish in _fish_exchange_defs():
 _t=_fish['template'];_expected=tuple(_fish[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting fish exchange reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Exact original25600 unused life gear; no equipped-fishing or item-use producer.
for _fishing in [{'template': 135929, 'metadata': 1, 'group': 21, 'max_stack': 1, 'flags4': 557847296, 'flags8': 120, 'record_sha256': '46de956a17a7eba6715a710340bda6224a92f4c4fbc4dc0aaecf4a9ecea7103b', 'native_stack_word': 0}, {'template': 135931, 'metadata': 1, 'group': 21, 'max_stack': 1, 'flags4': 557847296, 'flags8': 120, 'record_sha256': 'bec59846b619d5683b074c752c5dba3a191e087450d04d72b7a54ea99a4ceec5', 'native_stack_word': 0}]:
 from els_server.game_data import client_data as _fishing_data
 _t=_fishing['template'];_d=_fishing_data().item(_t)
 if (hashlib.sha256(_d['record']).hexdigest()!=_fishing['record_sha256'] or (_d['item_type'],_d['metadata'],_d['flags4'],_d['flags8'])!=(15,1,_fishing['flags4'],_fishing['flags8'])):raise ValueError('Original25600 life reward source')
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=(1,21,1):raise ValueError('Original25600 life reader conflict')
 VERIFIED_TEMPLATES[_t]=1;TEMPLATE_BAG_GROUPS[_t]=21;TEMPLATE_MAX_STACKS[_t]=1

# Exact original25602 unused life potion reward; no use or refresh endpoint.
from els_server.game_data import client_data as _life_potion_data
_life_potion=_life_potion_data().item(135953)
if (hashlib.sha256(_life_potion['record']).hexdigest()!='77c91092e1ed47958b423f0a3d8123f9f5eae59a2987e49b935e8f6dd2011650' or (_life_potion['item_type'],_life_potion['metadata'],_life_potion['flags4'],_life_potion['flags8'],struct.unpack_from('<I',_life_potion['record'],0x10)[0])!=(7,2,573575178,56,300)):raise ValueError('Original25602 reward reader source')
if 135953 in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[135953],TEMPLATE_BAG_GROUPS[135953],TEMPLATE_MAX_STACKS[135953])!=(2,4,300):raise ValueError('Conflicting original25602 reward reader')
VERIFIED_TEMPLATES[135953]=2;TEMPLATE_BAG_GROUPS[135953]=4;TEMPLATE_MAX_STACKS[135953]=300

# Exact existing El Essence: current KIM stack1000; old quest reward singleton
# was a bounded issuance amount, not this item's native stacking limit.
_essence=_smith_client_data().item(130208)
if (hashlib.sha256(_essence["record"]).hexdigest(),_essence["item_type"],_essence["metadata"],struct.unpack_from("<I",_essence["record"],0x10)[0])!=("def908d624a81559b11442227ffde76f36174a71b6ca42d82d35f89ed02e4cb1",7,2,1000):raise ValueError("Current El Essence source")
if (VERIFIED_TEMPLATES[130208],TEMPLATE_BAG_GROUPS[130208])!=(2,4):raise ValueError("El Essence inventory classification")
TEMPLATE_MAX_STACKS[130208]=1000


# Exact original48 T readers reuse the already verified circuit generator.
# Registration itself does not qualify a new raid reward source.
from els_server.domain.equipment_circuit_rules import catalog as circuit_inventory_catalog,standard_catalog
from els_server.game_data import client_data as _material_client_data
MATERIAL_DURABILITY = {}
for _t in (_chip_registration['template'], PASS_CHIP):
 _chip_item = _material_client_data().item(_t)
 _maximum, = struct.unpack_from('<h', _chip_item['record'], 0xc8)
 if _chip_item['flags4'] & 0x0f000000 != 0x01000000 or _maximum <= 0:
  raise ValueError('System chip native durability definition')
 MATERIAL_DURABILITY[_t] = _maximum
for _circuit in (*circuit_inventory_catalog()['materials'].values(),*standard_catalog()['materials'].values()):
 _t=_circuit['template'];_expected=(_circuit['metadata'],_circuit['registered_group'],_circuit['max_stack'])
 MATERIAL_DURABILITY[_t]=struct.unpack_from('<h',_material_client_data().item(_t)['record'],0xc8)[0]
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting original circuit material reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected
for _box in standard_catalog()['readers']:
 _t=_box['template'];_expected=tuple(_box[k]for k in ('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting standard circuit box reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Finite original raid readers. Actual new production requires a typed phase
# or owned-box source in the same writer; no generic grant is enabled here.
from els_server.domain.raid_reward_items import definitions as raid_reward_reader_definitions
for _raid_reader in raid_reward_reader_definitions():
 _t=_raid_reader['template'];_expected=tuple(_raid_reader[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting original raid reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Exact held-item readers only; existing source-specific factories stay closed.
from els_server.domain.consumable_extensions import inventory_definitions as _consumable_extensions
for _row in _consumable_extensions():
 _t=_row['template']
 if _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS.get(_t))!=(_row['metadata'],_row['group']):raise ValueError('Conflicting consumable extension')
 else:
  VERIFIED_TEMPLATES[_t]=_row['metadata'];TEMPLATE_BAG_GROUPS[_t]=_row['group'];TEMPLATE_MAX_STACKS[_t]=max(_row['max_stack'],LOCAL_MAX_STACK)if _row['max_stack']>1 else 1

# Five current native material bundles. Their producer and original owned-use
# consumer are qualified together; generic acquisition stays source-closed.
from els_server.domain.formal_pve_economy import policy as native_ordinary_bundle_policy
for _bundle_id in native_ordinary_bundle_policy()['new_reader_ids']:
 _bundle=native_ordinary_bundle_policy()['items'][str(_bundle_id)];_expected=tuple(_bundle[k]for k in('metadata','group','max_stack'))
 if _bundle_id in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_bundle_id],TEMPLATE_BAG_GROUPS[_bundle_id],TEMPLATE_MAX_STACKS[_bundle_id])!=_expected:raise ValueError('Conflicting native ordinary bundle reader')
 VERIFIED_TEMPLATES[_bundle_id],TEMPLATE_BAG_GROUPS[_bundle_id],TEMPLATE_MAX_STACKS[_bundle_id]=_expected

# Eight exact current Ariel reward/coupon readers. Keep all established tuples.
from els_server.domain.ariel_attendance_rules import definitions as ariel_attendance_definitions
for _t,_r in ariel_attendance_definitions().items():
 _expected=(_r['metadata'],_r['group'],_r['max_stack'])
 # Keep the newly accepted consumable provider's exact721053 tuple999.
 # The unchanged pinned Ariel/native record still proves its native500.
 if _t==721053 and _expected==(2,6,500) and (VERIFIED_TEMPLATES.get(_t),TEMPLATE_BAG_GROUPS.get(_t),TEMPLATE_MAX_STACKS.get(_t))==(2,6,999):continue
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Ariel item reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Exact ordinary daily-special readers; preserve every established tuple.
from els_server.domain.ariel_daily_special_rules import definitions as ariel_daily_definitions
for _t,_r in ariel_daily_definitions().items():
 _expected=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting daily-special item reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Exact existing-owned Mystic stone readers. Preserve established stack rules.
from els_server.domain.spell_socket_rules import definitions as _mystic_fill_definitions
for _row in _mystic_fill_definitions():
 _t=_row['template']
 if _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=(_row['metadata'],_row['group']):raise ValueError('Conflicting original mystic stone reader')
 else:
  VERIFIED_TEMPLATES[_t]=_row['metadata'];TEMPLATE_BAG_GROUPS[_t]=_row['group'];TEMPLATE_MAX_STACKS[_t]=_row['max_stack']

# Exact black-market source readers; registration never opens generic grants.
from els_server.domain.black_market_rules import definitions as black_market_readers
from els_server.domain.black_market_box_rules import catalog as black_market_boxes
for _market_reader in (*black_market_readers(),*black_market_boxes()['inner_readers']):
 _t=_market_reader['template'];_expected=tuple(_market_reader[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting market reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Original weapon upgrade coupons can be read from existing owned bags.
from els_server.domain.market_conversion_rules import owned_weapon_upgrade_coupons as _weapon_upgrade_readers
for _t in _weapon_upgrade_readers():
 _expected=(0,4,1)
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting weapon upgrade coupon reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Finite original role-change coupons are readers for existing owned items.
from els_server.domain.neblon_role_change_rules import definitions as _neblon_role_readers
for _r in _neblon_role_readers():
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Neblon role coupon reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Exact original armor-retention alias. Registration does not authorize production.
from els_server.domain.feta_coupon_rules import definition as _feta_keep_definition
_feta_keep=_feta_keep_definition()
_t=_feta_keep['template'];_expected=tuple(_feta_keep[k]for k in('metadata','group','max_stack'))
if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Feta keep reader')
VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Exact owned Marcus accessory gauge reader; source admission remains typed.
from els_server.domain.feta_gauge_rules import definition as _feta_gauge_definition
_t=30880;_expected=_feta_gauge_definition()
if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting Feta gauge reader')
VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Eight exact current Force readers, eight finite original clear-source books.
from els_server.domain.boosting_2026_force_inventory import catalog as _qualified_force_catalog
_qualified_force_sources={295762:[140010,140020,140030],311512:[34400],311518:[34440],311524:[34480],311527:[34500,34700],311066:[34380],311515:[34420],311521:[34460]}
for _force_template,_force_sources in _qualified_force_sources.items():
    _force_reader=_qualified_force_catalog()[_force_template]
    if (_force_reader['owned_only']is not False or _force_reader.get('qualified_clear_sources',[])!=_force_sources or _force_reader['native_inventory_reader']!=dict(metadata=0,group=4,consumed=304,count=1)):raise ValueError('Exact qualified Force reader/source proof')
    if _force_template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_force_template],TEMPLATE_BAG_GROUPS[_force_template],TEMPLATE_MAX_STACKS[_force_template])!=(0,4,999):raise ValueError('Qualified Force reader conflict')
    VERIFIED_TEMPLATES[_force_template]=0;TEMPLATE_BAG_GROUPS[_force_template]=4;TEMPLATE_MAX_STACKS[_force_template]=999

# Exact current job-box outputs retain their native ordinary/ice fashion bags.
from els_server.domain.owned_reward_boxes import definitions as _owned_box_readers
for _r in _owned_box_readers():
 _t=_r['template'];_tuple=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_tuple:raise ValueError('Owned box reader conflict')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_tuple
 if _r['group']in(7,27):FASHION_EQUIP_SLOTS[_t]=FASHION_POSITIONS[_r['equip_position']]

from els_server.domain.job_reward_boxes import definitions as _job_box_readers
for _r in _job_box_readers():
 _t=_r['template'];_tuple=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_tuple:raise ValueError('Conflicting job box output reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_tuple
 if _r['group']in(7,27):FASHION_EQUIP_SLOTS[_t]=FASHION_POSITIONS[_r['equip_position']]

# Current career boxes add exact original readers only; sources stay restricted.
from els_server.domain.promotion_reward_boxes import definitions as _career_box_readers
for _r in _career_box_readers():
 _t=_r['template'];_tuple=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_tuple:raise ValueError('Career box reader conflict')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_tuple
 if _r['group']in(7,27):FASHION_EQUIP_SLOTS[_t]=FASHION_POSITIONS[_r['equip_position']]

from els_server.domain.anniversary_exchange import definitions as _anniversary_exchange_readers
for _r in _anniversary_exchange_readers():
 _t=_r['template']
 if _t in VERIFIED_TEMPLATES:raise ValueError('Anniversary exchange reader conflict')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_r['metadata'],_r['group'],_r['max_stack']
 if _r['group']==7:FASHION_EQUIP_SLOTS[_t]=FASHION_POSITIONS[_r['equip_position']]

# Native furniture readers, including the three historical quest26770 rewards.
from els_server.domain.housing_expansion_rules import definitions as _housing_expansion_definitions
for _row in _housing_expansion_definitions():
 _t=_row['template'];_expected=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting housing expansion reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.furniture_rules import definitions as _small_furniture_definitions,QUEST_TEMPLATES as _quest_furniture
for _row in _small_furniture_definitions():
 _t=_row['template']
 if _t in _quest_furniture:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=(0,4,1):raise ValueError('Conflicting quest furniture reader')
 elif _t in VERIFIED_TEMPLATES or _t in TEMPLATE_BAG_GROUPS:raise ValueError('Conflicting furniture reader')
 VERIFIED_TEMPLATES[_t]=0;TEMPLATE_BAG_GROUPS[_t]=25;TEMPLATE_MAX_STACKS[_t]=1

# Original400154 seed-exchange ticket; grants require exact guild donation capability.
from els_server.domain.guild_coin_rules import definitions as _guild_coin_definitions
_guild_coin_definitions()
VERIFIED_TEMPLATES[400154]=2
TEMPLATE_BAG_GROUPS[400154]=4
TEMPLATE_MAX_STACKS[400154]=500

# Existing native secret box/reward-ticket readers; ticket acquisition is not added.
from els_server.domain.secret_clear_rewards import policy as _secret_reward_policy
for _row in _secret_reward_policy()[0]['readers']:
 _template=_row['template'];_shape=(_row['metadata'],_row['group'],_row['max_stack'])
 if _template in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template])!=_shape:raise ValueError('Conflicting secret reward reader')
 VERIFIED_TEMPLATES[_template],TEMPLATE_BAG_GROUPS[_template],TEMPLATE_MAX_STACKS[_template]=_shape

# Owner-authorized GM scrolls, using their original stackable special-item form.
from els_server.game_data import client_data as _scroll_client_data
for _t in (117534,117535,163313,710092):
 _item=_scroll_client_data().item(_t)
 if (_item['item_type'],_item['metadata'],_item['flags8'])!=(7,2,56):raise ValueError('GM scroll native inventory form')
 _stack=struct.unpack_from('<I',_item['record'],16)[0]
 if _stack!=300:raise ValueError('GM scroll original stack limit')
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting GM scroll registration')
 VERIFIED_TEMPLATES[_t]=2;TEMPLATE_BAG_GROUPS[_t]=4;TEMPLATE_MAX_STACKS[_t]=_stack


# Exact original task material/reward and approved expedition box readers.
from pathlib import Path as _TaskReaderPath
import json as _task_reader_json
for _row in _task_reader_json.loads((_TaskReaderPath(__file__).parents[1]/'data/special_task_readers.json').read_bytes()):
    from els_server.game_data import client_data as _task_client_data
    _native=_task_client_data().item(_row['template'])
    if hashlib.sha256(_native['record']).hexdigest()!=_row['record_sha256']:
        raise ValueError('Special task native inventory source')
    _t=_row['template']
    if _t in VERIFIED_TEMPLATES:
        if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=(_row['metadata'],_row['group']):
            raise ValueError('Conflicting special task inventory reader')
    else:
        VERIFIED_TEMPLATES[_t]=_row['metadata'];TEMPLATE_BAG_GROUPS[_t]=_row['group'];TEMPLATE_MAX_STACKS[_t]=_row['max_stack']


# Current guide direct rewards preserve established stack rules.
from els_server.domain.growth_guide import catalog as _guide_catalog
from els_server.domain.activity_2026_stack_policy import effective_stack as _guide_effective_stack
for _r in _guide_catalog()['reward_definitions']:
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_guide_effective_stack(_r['max_stack']))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_expected[:2]:raise ValueError('Conflicting growth guide reward reader')
 if _t not in VERIFIED_TEMPLATES:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Fixed guide children have the same original inventory and fashion slots.
from els_server.domain.growth_guide_boxes import catalog as _guide_box_catalog
from els_server.game_data import client_data as _guide_client_data
_guide_fashion_slots={}
for _r in _guide_box_catalog()['items']:
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_guide_effective_stack(_r['max_stack']))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_expected[:2]:raise ValueError('Conflicting guide child reader')
 if _t not in VERIFIED_TEMPLATES:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected
 if _r['group'] in (7,27):_guide_fashion_slots[_t]=FASHION_POSITIONS[_guide_client_data().item(_t)['equip_position']]
FASHION_EQUIP_SLOTS.update(companion_fashion_slots(_guide_fashion_slots))

# Native first-class reselection ticket, alongside the existing promotion box.
from els_server.domain.reselection_quest import definitions as _reselection_readers
for _r in _reselection_readers():
 _t=_r['template'];_expected=tuple(_r[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('First-class reselection reader conflict')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Verified existing-owned scroll variants; producer sources stay unchanged.
from els_server.domain.owned_scroll_families import register as register_owned_scrolls
register_owned_scrolls(VERIFIED_TEMPLATES,TEMPLATE_BAG_GROUPS,TEMPLATE_MAX_STACKS)

from els_server.domain.regional_drop_materials import definitions as _regional_material_readers
for _row in _regional_material_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Regional material reader conflict')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.pvp_material_exchange import catalog as _pvp_material_catalog
for _row in _pvp_material_catalog()['definitions']:
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting PvP specialization stone reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

# The old fragment remains a native owned-item reader; no new reward source.
from els_server.domain.pvp_specialization import catalog as _pvp_specialization_catalog
for _row in _pvp_specialization_catalog()['owned_readers']:
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting old PvP fragment reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.guild_farm_items import definitions as _guild_farm_seed_readers
for _row in _guild_farm_seed_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Conflicting current guild seed reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.guild_shop_items import definitions as _guild_shop_readers
for _row in _guild_shop_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES:
  if(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_shape[:2]:raise ValueError('Conflicting current guild shop classification')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape


# Current existing-owned guild skin licenses; acquisition sources stay unchanged.
from els_server.domain.guild_skins import definitions as _guild_skin_readers
for _row in _guild_skin_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Guild skin reader conflict')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.guild_quests import definitions as _guild_quest_readers
for _row in _guild_quest_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES:
  if(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_shape[:2]:raise ValueError('Conflicting guild quest reader')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.megaphone import definitions as _megaphone_definitions
for _t,_shape in _megaphone_definitions():
 if _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_shape[:2]:raise ValueError('Conflicting megaphone reader')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.guild_rename import definitions as _guild_name_card_readers
for _row in _guild_name_card_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Conflicting owned guild name card reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.character_rename import definitions as _character_name_cards
for _row in _character_name_cards():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:
  raise ValueError('Conflicting owned character name card reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

# Source-bound automatic expedition rewards; no new acquisition pool.
from els_server.domain.guild_expedition import definitions as _guild_expedition_readers
for _row in _guild_expedition_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES:
  if(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_shape[:2]:raise ValueError('Conflicting guild expedition reward')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape


# Exact original studio unlock ticket, with the existing common stack policy.
from els_server.domain.photo_zone_catalog import ticket_definition as _studio_ticket_definition
_studio_ticket=_studio_ticket_definition()
_t=_studio_ticket['template'];_shape=tuple(_studio_ticket[k]for k in('metadata','group','max_stack'))
if _t in VERIFIED_TEMPLATES and(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Conflicting studio unlock ticket reader')
VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.mentor_quests import definitions as _mentor_task_definitions
from els_server.domain.activity_2026_stack_policy import effective_stack as _mentor_stack
for _row in _mentor_task_definitions():
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']if _row['template']==710097 else _mentor_stack(_row['max_stack'])

# Current wedding readers share the existing ordinary inventory representation.
# This admits saved instances; wedding transactions own their actual sources.
from els_server.domain.wedding_items import definitions as _wedding_readers
for _row in _wedding_readers():
 _t=_row['template'];_shape=(_row['metadata'],_row['group'],_mentor_stack(_row['max_stack']))
 if _t in VERIFIED_TEMPLATES:
  if(VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Conflicting wedding item reader')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

# Exact named outputs of the approved anniversary box. New sources remain
# restricted by acquisition_policy to the original owned-box transaction.
from els_server.domain.relationship_boxes import definitions as _relationship_box_readers
for _row in _relationship_box_readers():
 _t=_row['template']
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting anniversary output reader')
 VERIFIED_TEMPLATES[_t]=_row['metadata'];TEMPLATE_BAG_GROUPS[_t]=_row['group']
 TEMPLATE_MAX_STACKS[_t]=_mentor_stack(_row['max_stack'])

# Current wedding readers; new acquisition is authorized separately.
from els_server.domain.wedding_gifts import definitions as _wedding_gift_readers
for _row in _wedding_gift_readers():
 _t=_row['template'];_expected=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting wedding gift reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected
 if _row['group']in(7,27):
  FASHION_EQUIP_SLOTS.update(resolve_slots_from_records({_t:FASHION_POSITIONS[_row['native_position']]},{_t:_guide_client_data().item(_t)['record']}))

from els_server.domain.pet_battle_quest import definitions as _pet_weekly_definitions
for _r in _pet_weekly_definitions():
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting original pet weekly material')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.pet_trainer_exchange import definitions as _pet_trainer_definitions
for _r in _pet_trainer_definitions():
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting original pet trainer output')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

from els_server.domain.periodic_item_readers import definitions as _season_pass_definitions
for _r in _season_pass_definitions():
 _t=_r['template'];_expected=(_r['metadata'],_r['group'],_r['max_stack'])
 if _t in VERIFIED_TEMPLATES and (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_expected:raise ValueError('Conflicting pass reward reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_expected

# Only the exchange readers missing in V137. Existing registrations and their
# acquisition policies keep their original precedence.
from els_server.domain.hidden_fashion import catalogue as _hidden_fashion_catalogue
from els_server.domain.companion_fashion import resolve_slots_from_records
from els_server.game_data import client_data as _hidden_fashion_client
for _row in _hidden_fashion_catalogue()['definitions']:
 _template = _row['template']
 _shape = (_row['metadata'], _row['group'], _row['max_stack'])
 if _template in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_template], TEMPLATE_BAG_GROUPS[_template], TEMPLATE_MAX_STACKS[_template]) != _shape:
   raise ValueError('Conflicting hidden fashion reader')
 else:
  VERIFIED_TEMPLATES[_template], TEMPLATE_BAG_GROUPS[_template], TEMPLATE_MAX_STACKS[_template] = _shape
 if _row['position'] and _template not in FASHION_EQUIP_SLOTS:
  _record = _hidden_fashion_client().item(_template)['record']
  FASHION_EQUIP_SLOTS.update(resolve_slots_from_records({_template: FASHION_POSITIONS[_row['position']]}, {_template: _record}))

from els_server.domain.npc_exchange_rules import definitions as _npc_readers
for _row in _npc_readers():
 _t=_row['template'];_shape=tuple(_row[k]for k in('metadata','group','max_stack'))
 if _t in VERIFIED_TEMPLATES:raise ValueError('Conflicting original NPC item reader')
 VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape
 if _row['group']in(7,27):
  _position=_row['equip_position']
  if _position not in FASHION_POSITIONS:raise ValueError('Unsupported original NPC fashion slot')
  from els_server.domain.companion_fashion import resolve_slots_from_records
  from els_server.game_data import client_data as _npc_data
  FASHION_EQUIP_SLOTS.update(resolve_slots_from_records({_t:FASHION_POSITIONS[_position]}, {_t:_npc_data().item(_t)['record']}))

from els_server.domain.festival_food import TEMPLATES as _festival_food
for _template in _festival_food:
 VERIFIED_TEMPLATES[_template]=2
 TEMPLATE_BAG_GROUPS[_template]=6
 TEMPLATE_MAX_STACKS[_template]=LOCAL_MAX_STACK

from els_server.domain.fusion_elixir_cubes import catalog as _fusion_elixir_cubes
for _t,_row in _fusion_elixir_cubes().items():
 _shape=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t])!=_shape[:2]:raise ValueError('Conflicting fused elixir box reader')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape

from els_server.domain.attendance_choice_boxes import inventory_definitions as attendance_choice_definitions
for _row in attendance_choice_definitions():
 if _row['template']in VERIFIED_TEMPLATES:raise ValueError('Duplicate attendance choice reward reader')
 VERIFIED_TEMPLATES[_row['template']]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_row['template']]=_row['group']
 TEMPLATE_MAX_STACKS[_row['template']]=_row['max_stack']

from els_server.domain.profession_switch_rules import ticket_definitions as _profession_change_tickets
for _row in _profession_change_tickets():
 _template=_row['template']
 VERIFIED_TEMPLATES[_template]=_row['metadata']
 TEMPLATE_BAG_GROUPS[_template]=_row['group']
 TEMPLATE_MAX_STACKS[_template]=_row['max_stack']

# Readers for retained medals/coupons. This adds no shop, quest or box source.
from els_server.domain.experience_items import definitions as _experience_definitions
for _row in _experience_definitions():
 _t=_row['template'];_shape=(_row['metadata'],_row['group'],_row['max_stack'])
 if _t in VERIFIED_TEMPLATES:
  if (VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t])!=_shape:raise ValueError('Conflicting experience item reader')
 else:VERIFIED_TEMPLATES[_t],TEMPLATE_BAG_GROUPS[_t],TEMPLATE_MAX_STACKS[_t]=_shape
