# TriageVerdict

A reusable **bug-report triage primitive** for GenLayer Intelligent
Contracts.

Anyone files a bug report — a title, a description, the stated affected
component, and 1–3 public evidence URLs (a proof-of-concept, an issue
thread, a code permalink, a failing test log). GenLayer validators then
**independently fetch the evidence and assess what each item actually
shows**: whether it demonstrates the reported bug, contradicts it, or is
inconclusive; the severity band of the bug it demonstrates; and the
component the evidence itself implicates. A deterministic gate aggregates
those per-evidence assessments **by majority** into a triage verdict —
validity (`VALID` / `INVALID` / `NEEDS_INFO`), severity band, and a
component verdict (`CONFIRMED` / `WRONG` with the corrected component /
`UNVERIFIED`) — stored on-chain, where any other contract or frontend can
read it with one view call.

This is the missing "is this report real, how bad is it, and is it filed
against the right component?" layer for security inboxes that today
depend on one maintainer's time and attention: reports wait days for a
first read, duplicates and wrong-component filings burn reviewer time,
and nobody can prove later what the first assessment was or what it was
based on.

## Who reuses this

- **Bug bounty platforms** — auto-acknowledge and pre-sort incoming
  reports by reading `get_verdict`: a `VALID`/`HIGH` report jumps the
  queue, an `INVALID` one is closed with an on-chain rationale, and the
  per-evidence audit trail shows reviewers exactly what was weighed.
- **Open-source maintainers** — triage an issue backlog without reading
  every attachment first; wrong-component reports arrive with the
  corrected component already named.
- **Disclosure coordinators** — get a neutral, reproducible first read
  that neither the reporter nor the vendor controls, with a challenge
  round if either side brings new evidence.
- **Audit and security-tooling builders** — gate downstream automation
  (notifications, escrowed bounty release, SLA clocks) on a
  network-produced triage verdict instead of a webhook from one server.

Deploy one contract and host any number of reports inside it, or deploy
a fresh instance per program — the contract holds no global state beyond
the reports themselves and an id counter.

## How it works

### Flow

1. **Submit** — anyone calls `submit_report(title, description,
   component, evidence_json)` with a title of 5–120 characters, a
   description of 20–2000 characters, the affected component's name, and
   a JSON list of 1–3 public evidence URLs (duplicates and non-URLs are
   rejected deterministically). The report receives the next sequential
   id and starts `OPEN`.
2. **Judge** — anyone calls `judge_report(id)`. Validators fetch the
   evidence and assess each item (see *Consensus* below); the consensus
   result is applied by deterministic code: the verdict tuple and the
   per-evidence assessment trail are stored, and the report moves to
   `JUDGED`.
3. **Challenge** — a `JUDGED` report may be challenged **exactly once**
   via `challenge_report(id, extra_evidence_json)`, which requires at
   least one **new** evidence URL not already attached to the report
   (combined set capped at 5 URLs). The report is re-triaged over the
   combined set — original evidence is re-read too, so a maintainer's
   later "fixed in release X" note counts — and the verdict may flip.
   After the challenge triage the report is `FINAL` and can never be
   judged or challenged again.
4. **Consume** — other builders read `get_verdict(id)` (one call:
   validity, severity, component verdict, corrected component, status),
   `get_report(id)` for the full record including the per-evidence
   assessment trail, `get_report_count()`, and
   `list_report_ids_by_status(status)` to enumerate reports in each
   state.

### State machine

```
Report: OPEN ──judge_report──▶ JUDGED ──challenge_report──▶ FINAL
                               (one challenge, ≥1 new evidence URL,
                                re-triaged over the combined set)
```

### Consensus: the equivalence rule

Judging "does this proof-of-concept actually demonstrate the bug?" is
non-deterministic — two honest triagers phrase their reasoning
differently. This contract therefore never compares free text. It pins
consensus to **decision fields**:

- The leader fetches every evidence item (`gl.nondet.web.render`) and
  asks an LLM to assess **each item independently**: its finding
  (demonstrates / contradicts / inconclusive), the severity band of the
  bug it demonstrates, the component the item itself implicates, and a
  one-sentence note.
- Each validator **independently re-fetches the same evidence and re-runs
  the same assessment** (custom validator via
  `gl.vm.run_nondet_unsafe`, following the docs' "independent
  verification is required" rule — a validator that only checks the
  leader's JSON shape is not consensus).
- The leader's result is accepted only if **the gate-derived verdict
  tuples are identical AND the sets of evidence classified as
  demonstrating, contradicting and inconclusive are identical AND the
  per-evidence severity votes of demonstrating items are identical**.
  Assessment notes are deliberately NOT compared — wording differs
  between models; verdicts and per-evidence facts are what downstream
  contracts consume, so those are what consensus pins down.
- The verdict itself is never taken from any verdict field the LLM
  declares. A deterministic **post-gate**, applied identically by the
  leader and every validator to their own assessment extraction, derives
  it by majority aggregation (below). An LLM that declares
  "VALID / CRITICAL" while its own assessments demonstrate nothing
  produces a stored `NEEDS_INFO`, not a stored false verdict. The LLM
  proposes assessments; arithmetic disposes.

### The post-gate: majority aggregation

The gate is a pure function of the per-evidence assessments:

- **Validity** — every evidence item votes with its finding:
  demonstrates → `VALID`, contradicts → `INVALID`, inconclusive →
  `NEEDS_INFO`. The option with strictly the most votes wins; a tie for
  first place resolves to `NEEDS_INFO`.
- **Severity** — counted only when validity is `VALID` (otherwise
  `NONE`), and only over demonstrating items (a contradicting or
  inconclusive item casts no severity vote). The band with the most
  votes wins; **a tie resolves DOWN to the lower band**, so split
  evidence can never inflate a severity. No severity votes at all
  yields `NONE`.
- **Component** — over demonstrating items only, an item confirms when
  the component it implicates matches the stated component
  (case/whitespace-insensitively) and dissents otherwise. `CONFIRMED`
  requires a **strict majority** of demonstrating items to confirm;
  `WRONG` requires a strict majority to dissent, and then the
  most-named dissenting component (ties broken by evidence order) is
  stored as the correction; anything else is `UNVERIFIED`.

**Why majority, not unanimity?** This is the deliberate design difference
from ClaimCheck's gate, and it exists because bug evidence is
heterogeneous in a way news sources are not. One working
proof-of-concept demonstrates a bug no matter how weak the accompanying
write-ups are, and a maintainer's "cannot reproduce" note does not
un-demonstrate it — so validity follows the weight of the evidence, not
its unanimity. The contradicting items are not hidden: they stay in the
on-chain assessment trail, and the challenge round lets either side add
evidence until the majority genuinely moves (the test suite includes a
challenge where two new contradicting items flip a `VALID` report to
`INVALID`). Severity, by contrast, is where inflation does real damage —
bounty expectations, SLA clocks — so severity ties deliberately resolve
*downward*.

## Contract API

| Method | Type | Caller | Purpose |
| --- | --- | --- | --- |
| `submit_report(title, description, component, evidence_json)` | write | anyone | File a report (title 5–120 chars, description 20–2000 chars, component name, 1–3 evidence URLs as a JSON list); returns the sequential report id |
| `judge_report(report_id)` | write | anyone | Run consensus triage of an `OPEN` report; stores verdict tuple + assessment trail, moves it to `JUDGED` |
| `challenge_report(report_id, extra_evidence_json)` | write | anyone | One-time challenge of a `JUDGED` report with ≥1 new evidence URL; re-triages over the combined set, moves it to `FINAL` |
| `get_report(report_id)` | view | — | Full record: submitter, title, description, component, evidence, status, verdict fields, per-evidence assessments, challenged flag, creation date |
| `get_verdict(report_id)` | view | — | Verdict dict — validity, severity, component verdict, corrected component, status (verdict fields `""` while `OPEN`) — the one-call integration point |
| `get_report_count()` | view | — | Number of reports submitted so far |
| `list_report_ids_by_status(status)` | view | — | Report ids (strings, submission order) in `OPEN`, `JUDGED`, or `FINAL` |

## Deploy on GenLayer Studio (Studio Next / Bradbury)

1. Open GenLayer Studio and create a new contract file with the contents
   of `contracts/triage_verdict.py`. Keep the first line intact — it
   pins the GenVM runner (`py-genlayer:1jb45aa8…`); unversioned `test` /
   `latest` aliases are rejected by the network.
2. Deploy the contract (constructor takes no arguments — note the
   explicit `__init__` in the source: the current SDK schema loader
   requires one, and it is also where the report id counter is
   initialized). Fund your Studio account from the testnet faucet first
   if needed.
3. File a report, e.g.
   `submit_report("Vault withdraw reentrancy drains user funds", "The Vault contract's withdraw function sends ether before updating the caller's balance...", "Vault", "[\"https://poc-a.example.com/vault-drain\"]")`.
4. Call `judge_report(1)` from any account and wait for validator
   consensus; read the outcome with `get_verdict(1)` / `get_report(1)`.
5. Optionally challenge once with new evidence:
   `challenge_report(1, "[\"https://issues-b.example.com/report-thread\"]")`.

## Tests

The suite uses the official **genlayer-test** framework in **Direct
Mode** (in-process execution, mocked web/LLM, captured-validator
replay):

```bash
python3 -m venv .venv
.venv/bin/pip install "genlayer-test==0.29.2"
.venv/bin/python -m pytest tests/ -v
```

Current status: **17 tests, all passing** (verified locally 2026-12-07,
genlayer-test 0.29.2, genvm v0.2.12 runner). Coverage:

- submission with sequential ids, per-report submitter recording, and
  all view functions (`get_report`, `get_verdict`, `get_report_count`,
  `list_report_ids_by_status`) returning the stored data;
- input validation: title/description length bounds, empty component,
  evidence count bounds, non-URL evidence, duplicate evidence — all
  rejected deterministically;
- the consensus happy paths: a demonstrating PoC stores
  `VALID`/`HIGH`/`CONFIRMED` (with the assessment in the audit trail), a
  contradicting item stores `INVALID`, an inconclusive one stores
  `NEEDS_INFO`, plus `run_validator()` confirming the validator
  **agrees** with the leader under identical evidence;
- the majority gate itself: two demonstrating items outvote one
  contradicting item (`VALID`, where a unanimity gate would stall);
  a 1–1 validity tie resolves to `NEEDS_INFO`; a severity majority wins
  (`HIGH` over `CRITICAL`, 2 votes to 1) while a severity tie resolves
  DOWN (`HIGH`/`MEDIUM` → `MEDIUM`);
- the component gate: a strict dissenting majority stores `WRONG` with
  the corrected component (`Router`); a 1–1 split stores `UNVERIFIED`
  with no correction;
- the deterministic gate ignoring an LLM-declared "VALID / CRITICAL"
  whose own assessments demonstrate nothing (stored `NEEDS_INFO`);
- a validator whose assessor extracts different per-evidence facts
  **disagrees** (`run_validator()` returns `False`) — the equivalence
  rule itself is under test, not just the happy outcome;
- the challenge flow: two new contradicting items flip `VALID` →
  `INVALID` and finalize the report; a second challenge is rejected;
  challenges without a genuinely new URL (repeat URL, empty list,
  malformed URL) are rejected without touching the report;
- judge guards: re-triaging a judged report and triaging unknown ids
  are rejected.

Note: Direct Mode downloads the GenVM runner/SDK matching the contract's
pinned header on first run (cached under `~/.cache/gltest-direct`). If
the newest genvm release has renamed its release assets, seed the cache
with the `genvm-universal.tar.xz` from the v0.2.12 release, which
contains this runner. (Pin genlayer-test 0.29.2 as above: newer
genlayer-test releases load a newer GenVM that currently fails to load
this runner pin with an "unexpected end of memory" error.) Studio Mode
(`gltest` CLI against a local Studio) can run the same scenarios
end-to-end with real multi-validator consensus.

## Design notes and prior art

Patterns deliberately borrowed from the official material:

- **IntelligentOracle** (genlayerlabs/intelligent-oracle): pinned runner
  header, defensive JSON extraction from LLM output, `gl.vm.UserError`
  for contract-level reverts, string-stored status enums.
- **GenLayer docs — The Equivalence Principle**: custom validator with
  `run_nondet_unsafe`, partial-field matching on decision fields,
  independent re-execution instead of leader-output-only checks,
  explicit handling of `gl.vm.Return` vs error results.
- **ClaimCheck** (same author): the submit → judge → one-challenge →
  final skeleton, per-item audit trail, and defensive fallbacks — with
  the aggregation rule redesigned for evidence triage (majority with
  downward severity ties instead of unanimity over stances).

TriageVerdict is a standalone primitive, distinct from both a
delivery-escrow design (it moves no funds and judges no deliverables)
and a fact-verdict oracle (it judges *evidence about a defect*, not the
truth of a factual claim, and its verdict is a three-part triage tuple,
not a single truth value).

## Limitations (stated plainly)

- **Evidence is public URLs.** Validators must be able to fetch them,
  so private PoCs or access-controlled attachments need a public
  snapshot page. Pages are truncated to 6,000 characters per item in
  the judging prompt, and assessment notes to 300 characters.
- **Judgment quality is model quality.** The equivalence rule
  guarantees validators *agree* on the verdict tuple and the
  per-evidence facts; it cannot guarantee the shared judgment is wise.
  Reports whose evidence is a runnable PoC or a failing test triage far
  more reliably than prose-only reports. The contract enforces
  structure, not wisdom.
- **Majority is a triage decision, not a proof.** A `VALID` verdict
  means the weight of the fetched evidence demonstrates the bug; it is
  a first read for humans and downstream automation, not a substitute
  for a maintainer's reproduction. The audit trail and the challenge
  round exist precisely so the majority can be inspected and moved.
- **One challenge, by design.** The single-challenge rule keeps
  verdicts final enough for downstream contracts to settle on.
  Workflows that need rolling re-evaluation should file a fresh report
  (cheap, and the id sequence gives a natural version history) rather
  than expect a mutable verdict.
- **An unreachable evidence item counts as inconclusive.** If every
  item fails to fetch on both sides, the agreed result is `NEEDS_INFO`
  with all-inconclusive assessments; the challenge flow (with a
  reachable new item) is the recovery path. Date granularity for
  `created_at` is one calendar day.
