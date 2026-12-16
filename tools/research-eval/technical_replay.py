"""Offline QA evaluation; candidate ranking never receives labels."""
import collections
import json
import pathlib
import runpy
import statistics
import sys
import unicodedata

root=pathlib.Path(__file__).parent
bench=runpy.run_path(str(root.parent/'research-retrieval-eval.py'))
BM25=bench['BM25']
RRF=bench['rrf']
legacy=bench['DeckLexical']
words=bench['words']
tokens_of=bench['tokens_of']
def ja_tokens(s):
    return tokens_of(unicodedata.normalize('NFKC',s))

def make_replay(path):
    methods=['existing_fallback','BM25_words','BM25_existing_JP_tokens','RRF_words_and_JP_tokens']
    vals={method:collections.defaultdict(list) for method in methods}
    ids=set()
    for item in map(json.loads,path.read_text().splitlines()):
        assert item['id'] not in ids
        ids.add(item['id'])
        q=item['query']; gold=set(item['gold']); wrong=set(item['wrong'])
        docs=sorted(item['docs'],key=lambda doc:doc['id'])
        assert len({d['id'] for d in docs})==len(docs)
        assert gold.isdisjoint(wrong) and (gold|wrong) <= {d['id'] for d in docs}
        texts=[d['text'] for d in docs]
        ja=BM25(texts,ja_tokens).rank(q)
        en=BM25(texts,words).rank(q)
        rankings=[legacy(texts).rank(q),en,ja,RRF(en,ja)]
        lang=item.get('lang','ja' if any('\u3040'<=ch<='\u30ff' or '\u4e00'<=ch<='\u9fff' for ch in q) else 'en')
        for method,ranking in zip(methods,rankings,strict=True):
            top=[docs[ix]['id'] for ix in ranking[:3]]
            for group in ('all',lang):
                record=vals[method][group]
                record.append((None if not gold else len(gold.intersection(top))/len(gold),
                               int(bool(top[:1] and top[0] in wrong)),
                               int(bool(top[:1] and top[0] in gold)),
                               len(top)))
    lines=[]
    for method in methods:
        for group, rows in sorted(vals[method].items()):
            rec=[x[0] for x in rows if x[0] is not None]
            lines.append({'method':method,'slice':group,'cases':len(rows),'answerable':len(rec),
                'recall_at_3':None if not rec else round(statistics.mean(rec),4),
                'wrong_first':sum(x[1] for x in rows),'valid_first':sum(x[2] for x in rows),
                'avg_candidates':round(statistics.mean(x[3] for x in rows),2)})
    return lines

if __name__=='__main__':
    print(json.dumps(make_replay(pathlib.Path(sys.argv[1])),ensure_ascii=False,indent=2))
