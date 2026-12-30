import json
d = json.load(open('evidence/ac3/summary.json', encoding='utf-8'))
manifest = {'total': d['total'], 'valid': d['valid'], 'killed': d['killed'], 'survived': d['survived'], 'timeout': d['timeout'], 'invalid': d['invalid'],
            'mutants': [{'id': r['id'], 'file': r['file'], 'group': r['group'], 'desc': r['desc'], 'valid': r['valid'], 'killed': r['killed'], 'timeout': r['timeout'], 'patch': 'mutants/patches/' + r['id'] + '.patch'} for r in d['results']]}
json.dump(manifest, open('mutants/manifest.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
with open('mutants/index.tsv', 'w', encoding='utf-8', newline='\n') as f:
    f.write('id\tfile\tgroup\tdesc\tkilled\n')
    for r in d['results']:
        f.write('%s\t%s\t%s\t%s\t%s\n' % (r['id'], r['file'], r['group'], r['desc'], r['killed']))
print('manifest written', len(d['results']))
