---
schema_version: 2
doc_type: design_spec
title: "Public Knowledge Platform: Owner Picks (2026-12-08)"
status: accepted
created: 2026-12-08
updated: 2026-12-08
feature_slug: public-knowledge-platform
owner: project owner
related_documents:
  - docs/project_plans/design-specs/public-knowledge-platform-decisions-2026-11-13.md
  - docs/project_plans/design-specs/research-foundry-public-knowledge-platform.md
  - docs/project_plans/PRDs/features/public-knowledge-platform-v1.md
---

# Public Knowledge Platform: Owner Picks (2026-12-08)

On 2026-12-08 the owner took the recommended option for every open
public-platform choice (decision request `req_01M961PYXYDSHWKY2A03SSHJGM`,
milestone node `node_01M7B7XSKCAHS7Q9MFKSSCHXDJ`). Owner intent is
paraphrased here. Anything published or uploaded still returns to the owner
before it goes out; this record publishes nothing by itself.

Owner follow-up answers (2026-12-08): the independent reviewer is recorded
as a role, not a name (D3); the removal deadline is 30 days (D4); no domain is
bought (D9); the walkthrough is drafted on the LAN only and published by the
owner (N6). Until a person is named to the reviewer role, no record may be
promoted to public.

## Spec §20 decisions

### D3. Roles and quorum: owner plus one independent reviewer

- The owner holds the curator, rights-owner, security and incident roles.
- The domain-reviewer role is held by an "independent reviewer, named on
  promotion". No person is named in this record; the owner names the reviewer,
  with that person's agreement, at the first promotion. Until then the
  two-person rule cannot be satisfied, so nothing is promoted to public.
- Two-person rule: promotion to public and retraction each need the owner and
  the independent reviewer. A curator never self-approves a required
  independent gate (spec §13), and rights clearance is never delegated to a
  model.

### D4. Removal contract: exact-version binding, successors, synchronous tombstone

- A public record binds to one exact assertion version
  (`assertion_id` + `assertion_version`); a change is a new version, never an
  in-place edit.
- A correction is a successor record that points at its predecessor
  (`predecessor_assertion_id` / `predecessor_assertion_version`); the
  predecessor stays addressable and shows that it was superseded.
- Removal is a tombstone: reads of a tombstoned record are blocked
  synchronously at the read path (the read returns the tombstone notice, not
  the content); caches and indexes reconcile asynchronously behind that
  block.
- Removal deadline: 30 days from a valid removal request to the tombstone
  being in force. A request still open past that deadline is a
  stop condition (D6).
- Scope: owner-curated content only. Public correction requests from readers
  are stage 5 and out of scope here.

### D6. Pilot: stop conditions now, numbers after the pilot

The pilot stops, and public reads are withdrawn until the owner restarts it,
on any of:

1. any protected health information in a public record;
2. any rights complaint unresolved past the D4 removal deadline;
3. any private identifier exposed in a public record or response (personal
   names or contact details beyond the published author line, private network
   addresses, internal hostnames, credentials or tokens, private file paths).

The spec §16.2 metric list is adopted as the measurement set. Numeric
thresholds and budgets are set after a baseline period, not before: no
baseline exists yet, so a number chosen now would be invented.

### D9. Stable identifiers and canonical URLs now; remote read access later

Identifiers are the ones the assertion ledger already issues; they are
content-derived and stable. The path scheme below is the one adopted under
this pick:

| Record | Identifier | Canonical path |
|---|---|---|
| Source assertion (exact version) | `ast_<sha256>` + version `N` | `{base}/a/{assertion_id}/v{N}` |
| Source assertion (latest version) | `ast_<sha256>` | `{base}/a/{assertion_id}` (redirects to the latest `v{N}`) |
| Source edition | `sed_<sha256>` | `{base}/s/{source_edition_id}` |
| Passage | `psg_<sha256>` | `{base}/p/{passage_id}` |

- `{base}` stays a placeholder: no domain is bought (cost $0). The owner picks
  a single public origin later; until then no canonical URL is published.
- Paths are never reused. A tombstoned record keeps its path and shows its
  tombstone notice (D4); a superseded version keeps its path and links to its
  successor.
- A read-only HTTP API is exposed only after the remote access profile
  qualifies (spec §11.1, §8). A hosted Knowledge MCP is not part of this pick;
  adding it is option B and a separate owner decision. The path scheme above is
  the hard-to-reverse part and is fixed now so that citations stay stable.

## Repository hygiene picks

- **N2 provider naming:** the model lane is a generic `gateway` provider
  (OpenAI-compatible) with an environment-supplied endpoint; deployment
  specifics live only in the deployment's private configuration.
- **N3 agent work notes:** `.claude/` work notes, progress trackers,
  findings, logs, reports, evidence and agent memory are no longer tracked in
  the public tree; they stay local or in a private mirror.
- **N4 history:** git history is not rewritten. The removed deployment
  endpoint is not a credential, the repository is already public, and a forced rewrite would break every clone and pull-request ref.
- **N5 contact:** the public development address stays as the package
  author contact.

## First outward artifact (N6)

The first outward piece is a short walkthrough of strictly sourced claims:
each claim shown with its exact source passage and source edition, drawn only
from sources whose cards allow public output. A card flag is not a rights
clearance (spec §12, §14.6); each source used is cleared by the owner before
publication.

Preconditions before a draft is worth reviewing:

1. Strict assertions from a real run bind to source content, not page
   furniture. Measured 2026-12-08: a real run's strict assertions were 12 of
   12 page navigation text, and both paper abstracts abstained. The ingest fix
   for that (abstract-bound assertions, chrome filtered) must land and be
   deployed, then a real run re-measured.
2. The draft is written on the LAN only. The walkthrough itself, and any
   release, site or post, is published only by the owner.
3. The owner allows the 2026-11-29 research run to be used, on two
   conditions: the owner clears each of its source cards personally, and the
   run is re-run under the ingest fix once that fix is deployed. The
   `allowed_for_public_output` flag on a source card is not a rights
   clearance.
