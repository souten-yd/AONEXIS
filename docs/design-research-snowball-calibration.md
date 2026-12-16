# Calibrate citation chasing without a fixed low ceiling

## Public retrieval pilot

We read [Imozuru](https://github.com/MaryCache/imozuru/blob/main/skills/imozuru/SKILL.md)
without installing or invoking it. Borrow its distinct original-source and
dead-end records and separate evidence gain from caps; do not copy its fixed
gear values. [TARCiS](https://www.bmj.com/content/385/bmj-2023-078384) treats
citation searching as a supplement and recommends following additional eligible
records and documenting direction, rounds and stopping reasons.

In one live OpenAlex lookup replay of the adjudicated corpus in
[Wohlin 2014, §4.3–4.6](https://www.wohlin.eu/ease14.pdf#page=7), start with
the three known seeds and measure discovery of the eight additional eligible
records on the author's list:

| Round | Newly screened candidate IDs in this replay | Additional eligible IDs |
| --- | ---: | ---: |
| 1 | 24 | 7 (backward) |
| 2 | 175 | 1 (forward, DOI 10.1109/metric.2003.1232452) |
| 3 | 20 | 0 |

The screening counts mix raw backward references and forward citations
restricted to 1995–2005, so are not the published study's denominators.
The pilot repeated the live lookup and reproduced the offline counts. This is
bibliographic reach with an author-adjudicated oracle, not a test of body
retrieval, production ranking, or suitability on Japanese engineering topics.
A cap of six additions cannot recover eight; a fixed one-round cap misses the
forward result. A third round in this case yielded no eligible increment.
The default proposal is not an estimate of a universally optimum budget.

Using the application's actual OpenAlex adapter, we then retrieved each of the
11 eligible seeds with 50 results per direction (one live call to the adapter
per seed), and replayed prefixes with the known eligible records as the oracle.
At 10 results/direction with five seeds: 4/8 eligible records, regardless of
whether the additions cap was six or twelve. At 25 results/direction with up to
eight seeds: 8/8 (7 then 1). At 50 with up to twelve seeds: also 8/8. This tests
joint settings, not their independent causal effects, and says nothing about
the application's relevance ranking or full-text retrieval.

## Draft configuration

Leave citation search off by default and require a separate experimental opt-in for the adjustable policy. These are independent of
the ordinary keyword-search and verification quotas:

| Control | Initial candidate | Admin range |
| --- | ---: | ---: |
| citation rounds | 3 | 1–8 |
| seeds per round | 8 | 1–12 |
| metadata items per seed and direction | 25 | 3–50 |
| candidates added to research | 12 | 1–40 |
| seed expansions per job | 15 | 1–40 |
| active citation data fetch time (seconds) | 60 | 10–180 |

No new destination or credentials. Extra citation passes rank lexically on the
host without calling the configured reranker or embedder. One seed expansion reserves at most three
provider requests; no claim that every reservation is three actual requests.
The existing provider only looks up the first 50 backward IDs for a seed and
returns at most one returned page per direction. This is an explicit limitation
to evaluate before broad adoption, along with Japanese non-DOI material,
candidate ranking, report evidence limits and original-text availability.

High overlap is a diagnostic, not sufficient evidence of saturation. A
productive chain can continue without a new keyword query. A stop on budget,
failure, incomplete index response or a full page does not prove exhaustion.
Use public academic-provider rows with a canonical HTTPS doi.org URL actually admitted to the source pool as seeds;
input URLs and local/private Knowledge are not admitted as citation seeds. Keep
the existing confidential and offline gates and egress policy.

## Before default changes

Compare 0/1/2/3+ citation rounds under matched effective budgets on frozen
public EMC/standards, Japanese and paper test sets. Evaluate discovery, original
passage access, version and applicability, required facets, final claim support
and latency separately. Include cases requiring a low-cited source or a source
past the first page. Use only verified source passages, not indexing records or
host labels, for a primary-source score.
