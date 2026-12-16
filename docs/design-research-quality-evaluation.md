# Deep Research: retrieval and citation-trail evaluation

## Findings and decisions

The current engine already has query decomposition and deduplication, source-quality weighting, a reranker → embedding → lexical fallback, a capped OpenAlex forward/backward traversal (opt-in), article fetch and post-draft verification. PR #1102 separately experiments with the coverage of applicable evidence and a bounded targeted follow-up. Do not introduce a second research loop or switch on search implicitly.

| Method | Primary basis | What changes here |
|---|---|---|
| Iterative, evidence-led subqueries | [IRCoT](https://aclanthology.org/2023.acl-long.557/), [Self-RAG](https://arxiv.org/abs/2310.11511) | Consider only an outstanding required facet or a conflict; reuse #1102. No new model training and no unbounded self-reflection. |
| Exact / partial lexical retrieval and fusion | [BEIR](https://arxiv.org/abs/2104.08663), [RRF](https://doi.org/10.1145/1571941.1572114) | Word BM25 is the next lexical fallback candidate, not a replacement for the current reranker. Defer char-gram fusion until a Japanese test and candidate-pool replay justify it. |
| Backward and forward citation search | [TARCiS](https://www.bmj.com/content/385/bmj-2023-078384), [OpenAlex limitations](https://help.openalex.org/data/works/citations/) | Check the original evidence and later citing work/replication as supplements to independent keyword retrieval. **Keep and rank novelty already returned in the terminal saturation round**; do not add hops or change thresholds. |
| Corrections / retractions | [Crossref Crossmark](https://www.crossref.org/documentation/crossmark/version-control-corrections-and-retractions) | Later: distinguish a reprint, replacement version, correction and retraction. Citation links are navigation, never proof. Missing update metadata does not certify validity. No new external connector here. |
| Grounded-claim and citation evaluation | [FActScore](https://aclanthology.org/2023.emnlp-main.741/), [ALCE](https://arxiv.org/abs/2305.14627), [DeepResearch Bench II](https://arxiv.org/abs/2601.08536) | Score support and required-facet recall separately, on fixed rubrics. Report citations to actual passages and track contradiction handling. |

## Offline retrieval: public BEIR SciFact

BEIR test split, 300 labelled queries over 5,183 title+abstract documents from [SciFact](https://aclanthology.org/2020.emnlp-main.609/). Every method gets the same corpus and top 10 result budget; no live LLM, Web search, user data, or document processing. Corpus scan using ControlDeck's lexical fallback formula (indexing its term-presence counts for feasibility; parity checked against application code on 10 bounded batches) is the lexical baseline, **not the complete ControlDeck search pipeline**. BM25 k1=1.2, b=.75; character trigrams inside normalized words; 100 candidates per list and RRF k=60. Timings are local Python ranking only, not installation, downloading, model, indexing or report time.

| Method | Macro recall@10 | nDCG@10 | Hit@10 | Ranking p50 ms (one run) |
|---|---:|---:|---:|---:|
| ControlDeck lexical formula | 69.58% | 55.95% | 71.00% | 1.77 |
| Word BM25 | 79.09% | 66.17% | 81.00% | 2.70 |
| Character-trigram BM25 | 80.04% | 66.38% | 81.33% | 23.30 |
| RRF, word + character | 80.08% | 68.42% | 81.67% | 25.86 |

The word-only fallback recovers most of the fusion recall gain with lower CPU time here. No inference about Japanese Power Electronics/EMC, web results, wrong versions, citation correctness, or end-to-end speed follows from this test. The current fallback tokenizes Japanese separately; do not replace that algorithm with the English results.

Reproduce using an existing project venv; download the public dataset separately (not in test CI):
```sh
curl -fL https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip -o /tmp/scifact.zip
echo '536e14446a0ba56ed1398ab1055f39fe852686ecad24a6306c80c490fa8e0165  /tmp/scifact.zip' | sha256sum -c -
PYTHONPATH=backend .venv/bin/python tools/research-retrieval-eval.py /tmp/scifact.zip
```

## Citation-trail correction and next gates

- Reproduced on the old policy: second round contains eight already-known records and one new relevant record; the 70% overlap cutoff discards all nine. The change retains the one relevant record **through the existing quality ranking and document cap**, retains zero if irrelevant, and schedules no more citation traversal when saturated. The terminal relevance step can now do some work; no new OpenAlex request, source class, permission, authentication, or use of private data. No default changes.
- The duplicate-identity issue (a shared title can conflate distinct DOI works) is separate. Fixing it needs canonical-ID handling across seed selection, candidate dedup and downstream insertion, with tests for aliases, versions, conflicts, and unknown DOI. The current fix makes no identity guarantee.
- Candidate A/B before adoption: freeze a bilingual corpus and query set; include public or synthetic technical inquiries (model/version, units, test conditions), material with no direct answer, errata, contradictory sources and multiple mirrors of one study. Freeze required facets and labels before running. Compare BASE / lexical rerank change alone / bounded citation trail change alone / combined. Use the same model, available source pool, depth, exploration and verification slots; keep final verification reserve untouched. Cite exact pages or passages and compare supported-facet recall, unique primary passages added per additional call, unsupported/conflicting claims, report failure rate, and median/p95 runtime. Use blinded human or gold-passage adjudication on disagreement; do not score only by prose length or retrieved-document count.
- Forward titles may contain follow-up or replication, but do not imply stance. Prefer primary/version-matched evidence, treat unknown applicability separately, stop after a round with no useful gain under the existing deadline/budget. In locked/private execution use only already-authorized local evidence; never transmit private DOI/query/title. For approved public runs, log only bounded counts by direction, duplicate/no-gain/cap reasons and accepted applicable sources; no raw report/URL/document in export. These diagnostics and integration changes are future work.

## Independent bilingual technical replay (2026-12-16)

Outside the SciFact test, a separate fixture author froze 10 synthetic questions, 50 candidate passages, and per-question applicable/inapplicable document IDs before seeing any ranking. Includes same-scope contradictory evidence (both sides are gold), a version-mismatched mirror, no valid answer, Japanese request with English evidence, equivalent unit conversions and similar but wrong test methods. Frozen set SHA-256: `e0a318271a78cf589036080d77786f14c9dad1b4d4850e343d9b67ae96c0b3a1`. Input ranking does not see labels. Recall averages over answerable queries; the explicitly inapplicable top result count uses all queries. All methods get 3 results; document relevance is not factual answer accuracy.

| Method | Overall recall@3 (9 answerable) | Japanese recall@3 (5) | Inapplicable #1 (10 cases) |
|---|---:|---:|---:|
| Existing lexical formula | 88.89% | 80% | 3 |
| Word BM25 from SciFact comparison | 66.67% | 40% | 3 |
| BM25 retaining current Japanese tokenization + NFKC | 88.89% | 80% | 2 |
| RRF of word and Japanese-token BM25 | 88.89% | 80% | 3 |

Do not replace the fallback: English word BM25 lost half the applicable Japanese recall in this small test. The tokenizer-preserving variant matches recall and avoids one inapplicable first result; insufficient evidence for deployment, and it still misses conditions/cross-language material. Preserve this regression set and expand it before ranking changes.

The existing URL/provider classifier is a useful ranking hint but cannot enforce “primary-only”: in separate synthetic examples, it called a repository mirror, a university-hosted survey and an index with metadata only primary, while marking an original datasheet on an unfamiliar domain secondary. The conservative gate should use excerpt-level evidence type, source identity/version and applicability; mirrors count under the original provenance, and unknown provenance is not elevated to primary. This is a prospective change; this replay does not change classification, permissions, search, or synthesis.

```sh
PYTHONPATH=backend .venv/bin/python tools/research-eval/technical_replay.py tools/research-eval/fixtures/technical-jp-en.jsonl
```
