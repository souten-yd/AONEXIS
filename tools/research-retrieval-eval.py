"""Offline evidence-document retrieval comparison, not an end-to-end QA test."""
import argparse
import collections
import heapq
import json
import math
import re
import statistics
import zipfile
import time
import unicodedata

from app.workflows.research_tools import lexical_scores, tokens_of

def words(text):
    return re.findall(r'[^\W_]+', unicodedata.normalize("NFKC", text).casefold())

def chars(text):
    return [form[i:i+3] for word in words(text) for form in [f'^{word}$'] for i in range(len(form)-2)]

class BM25:
    def __init__(self, docs, tokens):
        self.tokens = tokens
        self.post = collections.defaultdict(list)
        lens = []
        for ix, text in enumerate(docs):
            c = collections.Counter(tokens(text))
            lens.append(c.total())
            for term, count in c.items():
                self.post[term].append((ix, count))
        self.n = len(lens)
        avg = statistics.mean(lens)
        self.norm = [1.2 * (.25 + .75 * n / avg) for n in lens]
        self.idf = {term: math.log1p((self.n - len(p) + .5) / (len(p) + .5))
                    for term, p in self.post.items()}

    def rank(self, q):
        scores = collections.defaultdict(float)
        for term in sorted(set(self.tokens(q))):
            for ix, tf in self.post.get(term, ()):
                scores[ix] += self.idf[term] * (tf * 2.2 / (tf + self.norm[ix]))
        return heapq.nsmallest(100, scores, key=lambda ix: (-scores[ix], ix))

def rrf(*lists):
    scores = collections.defaultdict(float)
    for ranked in lists:
        for rank, ix in enumerate(ranked, 1):
            scores[ix] += 1 / (60 + rank)
    return sorted(scores, key=lambda ix: (-scores[ix], ix))

class DeckLexical:
    """Exact current fallback formula, indexed so the benchmark can scan a corpus."""
    def __init__(self, texts):
        self.texts = texts
        self.post = collections.defaultdict(list)
        for ix,text in enumerate(texts):
            for token in set(tokens_of(text)):
                self.post[token].append(ix)
        self.n = len(texts)
        self.norm = [1 + len(text) / 3000 for text in texts]

    def rank(self, q):
        scores = collections.defaultdict(float)
        for token in sorted(set(tokens_of(q))):
            post = self.post.get(token, ())
            w = math.log(1 + self.n / (1 + len(post)))
            for ix in post:
                scores[ix] += w
        return heapq.nsmallest(100, scores, key=lambda ix: (-round(scores[ix] / self.norm[ix],12), ix))

def main(path):
    with zipfile.ZipFile(path) as z:
        c = sorted(map(json.loads,z.read('scifact/corpus.jsonl').splitlines()),key=lambda d:d['_id'])
        ids = {d['_id']:i for i,d in enumerate(c)}
        q = {x['_id']:x['text'] for x in map(json.loads,z.read('scifact/queries.jsonl').splitlines())}
        gold = collections.defaultdict(set)
        for line in z.read('scifact/qrels/test.tsv').decode().splitlines()[1:]:
            qry, doc, rel = line.split('\t')
            if int(rel) > 0: gold[qry].add(ids[doc])
    docs = [(d['title'] + ' ' + d['text']) for d in c]
    w,c = BM25(docs,words),BM25(docs,chars)
    baseline = DeckLexical(docs)
    # Check order against actual application scoring on small batches.
    sample = docs[:200]
    for query in list(q.values())[:10]:
        ss = lexical_scores(sample, query)
        expected = sorted((i for i,x in enumerate(ss) if x>0), key=lambda i: (-round(ss[i],12),i))[:100]
        assert DeckLexical(sample).rank(query) == expected
    results = collections.defaultdict(list)
    times = collections.defaultdict(list)
    for qi,g in sorted(gold.items()):
        t = time.perf_counter()
        ranks = (baseline.rank(q[qi]),)
        times['deck_lexical_formula'].append(time.perf_counter()-t)
        t = time.perf_counter()
        a = w.rank(q[qi])
        times['word_bm25'].append(time.perf_counter()-t)
        t = time.perf_counter()
        b = c.rank(q[qi])
        times['char3_bm25'].append(time.perf_counter()-t)
        t = time.perf_counter()
        f = rrf(a,b)
        times['rrf'].append(time.perf_counter()-t + times['word_bm25'][-1] + times['char3_bm25'][-1])
        for name, ds in zip(times, (*ranks,a,b,f)):
            ranks_top = [i for i,x in enumerate(ds[:10],1) if x in g]
            dcg = lambda rs: sum(1 / math.log2(i+1) for i in rs)
            results[name].append((len(ranks_top)/len(g), dcg(ranks_top)/dcg(range(1,min(10,len(g))+1)), float(bool(ranks_top))))
    print(f'documents={len(docs)} queries={len(gold)} corpus=BEIR/scifact split=test')
    for name, xs in results.items():
        rec, ndcg, hit = (100 * statistics.mean(x) for x in zip(*xs))
        print(f'{name}: recall@10={rec:.2f}% nDCG@10={ndcg:.2f}% hit@10={hit:.2f}% p50_query_ms={1000*statistics.median(times[name]):.2f}')

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('archive')
    main(parser.parse_args().archive)
