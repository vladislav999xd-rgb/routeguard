import json, hashlib, re
from pathlib import Path
root=Path(__file__).parent
sources=json.loads((root/'sources.json').read_text(encoding='utf-8'))
D=set('identifier version title approval_year current icd_codes age_category source_url section source_text'.split())
R=set('identifier assignment_kind service_name diagnosis_codes conditions required_information exclusions reference_event minimum_interval maximum_interval unit evidence_quote'.split())
assert len(sources)==5 and len({(x['id'],x['version']) for x in sources})==5
n=0
for s in sources:
 p=json.loads((root/s['import_file']).read_text(encoding='utf-8')); d=p['document']
 assert set(p)=={'document','rules'} and set(d)==D and d['current'] is False
 assert d['source_url'].startswith('https://cr.minzdrav.gov.ru/')
 assert d['identifier']==s['id'] and d['version']==s['version'] and d['source_text']==s['quote']
 assert hashlib.sha256(d['source_text'].encode()).hexdigest()==s['source_excerpt_sha256']
 assert len(p['rules'])==s['import_rule_count']
 for r in p['rules']:
  assert set(r)==R and r['evidence_quote'] in d['source_text']
  assert set(r['diagnosis_codes']).issubset(d['icd_codes'])
  assert 0<=r['minimum_interval']<=r['maximum_interval'] and r['unit']=='weeks'
  assert re.search(rf"(?<!\d){r['minimum_interval']}\s*[-–—]\s*{r['maximum_interval']}\s*недел\w*",r['evidence_quote'])
  n+=1
assert n==2
print('OK: 5 documents, 2 inactive draft rules, 3 pending rule types; no clinical approval. Format-only validation.')
