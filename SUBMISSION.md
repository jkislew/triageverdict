# Portal submission — ready to paste

Category: **Builders → Intelligent Contracts**

Below are the exact field texts for the GenLayer Portal contribution form.
Replace `https://github.com/jkislew/triageverdict` with the public GitHub repository URL once the code is
pushed, and `0x45d42f2679f335663d4185839cBc156C062c3EeF` with the deployed Studio contract
address once deployed.

---

## Title

TriageVerdict — a consensus bug-report triage primitive for GenLayer

## Short description (≤1000 characters)

A reusable GenLayer Intelligent Contract that turns any bug report plus
1–3 public evidence URLs into an on-chain consensus triage verdict.
Validators independently fetch the evidence and assess what each item
shows (demonstrates / contradicts / inconclusive, a severity band, and
the component it implicates); a deterministic majority gate derives
VALID, INVALID, or NEEDS_INFO, a severity band with ties resolving
downward, and a component verdict (CONFIRMED, or WRONG with the
corrected component). Bounty platforms and maintainers read the result
with one get_verdict call. Includes a one-time challenge flow that
re-triages a report with new evidence.

## Long description

**The problem.** Every security inbox — bounty programs, open-source
maintainers, disclosure coordinators — runs on human first reads.
Reports wait days for triage, duplicates and wrong-component filings
burn reviewer time, severity is argued from confidence instead of
evidence, and afterwards nobody can prove what the first assessment was
or what it was based on. The first read is a judgment over public
evidence, yet today it is made by one person's inbox.

**The primitive.** TriageVerdict turns that first read into a
standalone, reusable Intelligent Contract:

- Anyone files a report — title (5–120 characters), description
  (20–2000 characters), the stated affected component, and 1–3 public
  evidence URLs (a PoC, an issue thread, a code permalink, a failing
  test log). Input is validated deterministically: length bounds, URL
  shape, no duplicates. The report gets a sequential id and starts
  `OPEN`.
- On `judge_report`, validators **independently fetch every evidence
  item** and assess each one with an LLM: its finding (`demonstrates` /
  `contradicts` / `inconclusive`), the severity band of the bug it
  demonstrates, and the component the item itself implicates, with a
  one-sentence note. Consensus uses a custom equivalence rule
  (`gl.vm.run_nondet_unsafe`): the leader's result stands only if each
  validator's own re-assessment produces the **identical gate-derived
  verdict tuple AND the identical per-evidence finding sets AND the
  identical per-evidence severity votes**. Notes are never compared —
  verdicts and per-evidence facts are what consumers act on, so those
  are what consensus pins down.
- The verdict is never taken from any verdict field the LLM declares. A
  deterministic **post-gate**, applied identically on both sides,
  derives it by majority aggregation: each evidence item votes its
  finding for validity (strictly most votes wins, ties resolve to
  `NEEDS_INFO`); severity is counted only over demonstrating items when
  the report is `VALID`, the majority band wins, and **severity ties
  resolve DOWN to the lower band** so split evidence can never inflate
  a severity; the component is `CONFIRMED` only on a strict confirming
  majority of demonstrating items, `WRONG` — with the majority's
  alternative recorded as the correction — on a strict dissenting
  majority, and `UNVERIFIED` otherwise. An LLM that declares
  "VALID / CRITICAL" while its own assessments demonstrate nothing
  yields a stored `NEEDS_INFO`. The LLM proposes assessments;
  arithmetic disposes.
- Majority aggregation is a deliberate design choice, not a shortcut:
  bug evidence is heterogeneous, so one working proof-of-concept
  demonstrates a bug no matter how weak the accompanying write-ups are.
  Contradicting items are not hidden — they remain in the on-chain
  assessment trail, and a `JUDGED` report can be **challenged exactly
  once** with at least one genuinely new evidence URL: the report is
  re-triaged over the combined set (originals are re-read, so a later
  "fixed in release X" note counts) and the verdict may flip. After the
  challenge the report is `FINAL` — final enough for downstream
  contracts to settle on.
- Consumers integrate with one view call, `get_verdict(id)`;
  `get_report(id)` exposes the full audit trail (per-evidence findings,
  severity votes, implicated components, notes), and
  `list_report_ids_by_status` enumerates the `OPEN → JUDGED → FINAL`
  state machine.

**Why it is reusable.** One deployment hosts any number of reports; the
contract is program-agnostic and moves no funds — it produces one
portable triage tuple that bounty platforms (queue sorting, SLA
clocks), maintainers (backlog triage, wrong-component rerouting), and
disclosure coordinators (a neutral first read neither side controls)
can each consume in their own way. It is deliberately distinct from
escrow-style contracts (no deliverables, no payouts) and from
fact-verdict oracles: it judges *evidence about a defect*, not the
truth of a factual claim, and answers three questions — is it real, how
bad is it, is it filed against the right component — instead of one.

**Quality signals.** Readable, commented source following the official
IntelligentOracle conventions (pinned GenVM runner header, defensive
LLM JSON parsing, string-stored enums); a 17-test Direct Mode suite
with the official genlayer-test framework — all passing — covering
submission and validation, `VALID` / `INVALID` / `NEEDS_INFO` storage,
the majority gate (demonstrating items outvoting a contradicting one),
validity ties resolving to `NEEDS_INFO`, severity majority and
downward tie resolution, component `CONFIRMED` / `WRONG`-with-correction
/ `UNVERIFIED` outcomes, the gate ignoring LLM-declared verdicts,
validator disagreement on per-evidence facts (`run_validator()`
returning `False`), the challenge flip to `FINAL`, rejection of
second/source-less challenges, and judge guards. The README documents
the state machine, the equivalence rule, the gate's majority semantics
and why they differ from a unanimity gate, Studio deployment steps, and
the primitive's limitations honestly (public-URL evidence, judgment
quality bounded by evidence quality, majority as a first read rather
than a proof, one challenge by design).

## Evidence / links

- Repository: `https://github.com/jkislew/triageverdict`
- Contract (GenLayer Studio): `0x45d42f2679f335663d4185839cBc156C062c3EeF`
