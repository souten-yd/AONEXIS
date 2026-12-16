# Research quality diagnostic snapshot v1

This prototype is an explicit, content-free contract, not wired to the live
worker or export UI. It complements #1102 (coverage retries): it does not
schedule work, alter budgets, auto-send anything, or grant access to protected data.

Record counts at operation boundaries: a search call is an actual outbound or
local search invocation (not a proposed query); citation calls are separately
counted and not double-counted; a round is a completed expansion batch. Count
eligible sources after deduplication and applicable evidence screening.
Persist the actual effective policy limits independently of observed usage and
preserve the specific stop cause. Zero means measured zero, null means missing.
 
Each score carries its own earned/eligible counts:
 
- Required facet coverage: required facets supported / required facets planned.
- Primary reach: required facets with a verified applicable original read / required facets planned.
- Primary support: claims supported by an applicable original passage / factual claims checked.
- Claim support: claims supported / factual claims checked.
- Citation match: linked citations that support their claims / linked citations reviewed.
- Independent corroboration: eligible facets with independently originating evidence /
  facets requiring corroboration; mirrors don't count as independent.
- Contradiction resolution: conflicts resolved with evidence / conflicts detected.
 
Compare only identical frozen benchmark items; do not compare before/after on
moving denominators. A report with call-limit stops while still gaining relevant
sources suggests testing a higher cap. Repeated rounds with zero eligible gain
suggest earlier saturation. Poor primary reach + fetch failures suggests changing
retrieval rather than raising citation rounds. Poor citation match despite good
primary reach suggests fixing evidence-to-claim binding.
 
Before runtime integration, enforce authenticated owner/admin access, apply
trusted clearance for all contributing data (including unlocked private inputs),
and fail closed on unknown clearance. No raw query, answer, excerpt, source
title/URL/path, identifier, or timestamp enters this payload. Export should be
an explicit local user action and receive its own route review.
