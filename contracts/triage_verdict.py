# v0.2.17
# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
r"""
TriageVerdict — a reusable bug-report triage primitive for GenLayer.

Anyone files a bug report — a title, a free-text description, the name of
the affected component, and 1-3 public evidence URLs (a proof-of-concept,
an issue thread, a code permalink, a failing test log). GenLayer
validators then *independently* fetch the evidence and assess, with an
LLM, what each evidence item actually shows:

  * a finding — does this item demonstrate the reported bug, contradict
    it, or is it inconclusive about it?
  * a severity band for the bug it demonstrates (if it demonstrates one),
  * the component the evidence itself points to.

Consensus is reached with a custom equivalence rule (see
`_evaluate_report`): the leader's result is accepted only if a validator's
independent re-assessment produces the identical derived verdict tuple
AND the identical per-evidence facts (finding sets and severity votes).

The verdict itself is never taken from the LLM's say-so: a deterministic
post-gate, applied identically by the leader and every validator, derives
it from the agreed per-evidence assessments by MAJORITY aggregation:

  * validity — each evidence item votes with its finding (demonstrates ->
    VALID, contradicts -> INVALID, inconclusive -> NEEDS_INFO); the
    option with strictly the most votes wins, a tie for first place
    resolves to NEEDS_INFO;
  * severity — counted only over demonstrating items and only when the
    validity is VALID; the band with the most votes wins and a tie
    resolves DOWN to the lower band, so split evidence can never inflate
    a severity;
  * component — CONFIRMED only when a strict majority of demonstrating
    items point at the stated component; WRONG (with the majority's
    alternative component recorded as the correction) when a strict
    majority points elsewhere; UNVERIFIED otherwise.

Majority aggregation — instead of ClaimCheck-style unanimity over
sources — is the deliberate design difference: bug evidence is
heterogeneous, so one strong proof-of-concept among weak write-ups still
triages as VALID, while every contradicting item stays visible in the
on-chain audit trail for maintainers to weigh themselves.

The consensus verdict is stored on-chain, so other builders can consume
it with a plain view call (`get_verdict`): bounty platforms that
auto-acknowledge incoming reports, maintainers who sort an issue queue
by network-assessed severity, disclosure coordinators who need a neutral
first read, and any flow that needs "is this report real, how bad is it,
and is it filed against the right component?" answered by a network
instead of one triager's inbox.

State machine
-------------
Report: OPEN -> JUDGED -> FINAL
        (judge_report moves OPEN -> JUDGED; one optional challenge,
        which re-judges the report over its original evidence plus at
        least one new evidence URL, moves JUDGED -> FINAL; FINAL is
        terminal)

Only deterministic code writes verdicts or state. The LLM proposes
per-evidence assessments; validators verify them against independently
fetched evidence; the gate and the state machine apply the outcome.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from genlayer import *
import genlayer.gl as gl


# ---------------------------------------------------------------------------
# Storage records. Enum-like values are stored as plain strings because Enum
# payloads are not natively encoded in GenVM storage.
# ---------------------------------------------------------------------------

@allow_storage
@dataclass
class Report:
    submitter: str          # hex address of the reporting party
    title: str              # short report title
    description: str        # free-text report body
    component: str          # affected component as stated by the reporter
    evidence_json: str      # JSON list of evidence URLs (grows on challenge)
    status: str             # OPEN | JUDGED | FINAL
    validity: str           # "" until judged, then VALID | INVALID | NEEDS_INFO
    severity: str           # "" until judged, then CRITICAL | HIGH | MEDIUM | LOW | NONE
    component_verdict: str  # "" until judged, then CONFIRMED | WRONG | UNVERIFIED
    corrected_component: str  # majority's alternative component when WRONG, else ""
    assessments_json: str   # JSON list of per-evidence assessments (audit trail)
    challenged: u256        # 0 until the single allowed challenge has been used
    created_at: str         # ISO date the report was submitted


# Report statuses
_RS_OPEN = "OPEN"
_RS_JUDGED = "JUDGED"
_RS_FINAL = "FINAL"

# Validity outcomes produced by the deterministic gate
_VAL_VALID = "VALID"
_VAL_INVALID = "INVALID"
_VAL_NEEDS_INFO = "NEEDS_INFO"

# Severity bands produced by the deterministic gate
_SEV_CRITICAL = "CRITICAL"
_SEV_HIGH = "HIGH"
_SEV_MEDIUM = "MEDIUM"
_SEV_LOW = "LOW"
_SEV_NONE = "NONE"

# Severity ordering, used only to resolve vote ties DOWNWARD
_SEV_RANK = {_SEV_LOW: 1, _SEV_MEDIUM: 2, _SEV_HIGH: 3, _SEV_CRITICAL: 4}
_SEV_BANDS = (_SEV_CRITICAL, _SEV_HIGH, _SEV_MEDIUM, _SEV_LOW)

# Component outcomes produced by the deterministic gate
_COMP_CONFIRMED = "CONFIRMED"
_COMP_WRONG = "WRONG"
_COMP_UNVERIFIED = "UNVERIFIED"

# Per-evidence findings produced by the non-deterministic evaluation
_F_DEMONSTRATES = "demonstrates"
_F_CONTRADICTS = "contradicts"
_F_INCONCLUSIVE = "inconclusive"

_MIN_TITLE_CHARS = 5
_MAX_TITLE_CHARS = 120
_MIN_DESC_CHARS = 20
_MAX_DESC_CHARS = 2000
_MAX_COMPONENT_CHARS = 80
_MAX_EVIDENCE = 3            # evidence URLs allowed at submission time
_MAX_COMBINED_EVIDENCE = 5   # evidence URLs allowed after the challenge
_MAX_EVIDENCE_CHARS = 6000   # per page, keeps prompts bounded
_MAX_NOTE_CHARS = 300


def _addr_str(addr) -> str:
    """
    Normalize any address representation (Address object, raw 20 bytes, or
    hex string) to the canonical checksummed hex form, so an address stored
    at submission time always matches the same party's sender address later.
    """
    if isinstance(addr, Address):
        return addr.as_hex
    return Address(addr).as_hex


def _parse_json_dict(raw) -> dict:
    """Defensively extract a JSON object from an LLM response (oracle-style)."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    first = raw.find("{")
    last = raw.rfind("}")
    if first == -1 or last == -1 or last < first:
        return {}
    try:
        parsed = json.loads(raw[first:last + 1])
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_url_list(raw_json: str) -> list:
    """Parse a JSON list argument the way the escrow parses its JSON inputs."""
    parsed = _parse_json_dict('{"u": ' + raw_json + "}").get("u")
    return parsed if isinstance(parsed, list) else []


def _validate_url(url) -> str:
    """Basic deterministic URL shape check, shared by submit and challenge."""
    if not isinstance(url, str):
        raise gl.vm.UserError("Evidence must be http(s) URLs.")
    cleaned = url.strip()
    if not (
        cleaned.startswith("https://") or cleaned.startswith("http://")
    ):
        raise gl.vm.UserError("Evidence must be http(s) URLs.")
    if len(cleaned) <= len("https://") or " " in cleaned:
        raise gl.vm.UserError("Evidence must be http(s) URLs.")
    return cleaned


def _norm_component(name) -> str:
    """Case/whitespace-insensitive component key for gate comparisons."""
    return " ".join(str(name).split()).lower()


def _derive_verdict(assessments: list, stated_component: str) -> tuple:
    """
    The deterministic post-gate. It runs identically inside the leader's
    and every validator's evaluation, over that node's own per-evidence
    assessment extraction, so the verdict that enters consensus is a pure
    function of the assessments — never of any verdict field the LLM
    declares. Returns (validity, severity, component_verdict,
    corrected_component).

    Validity (majority over evidence findings):
      every item votes VALID (demonstrates), INVALID (contradicts) or
      NEEDS_INFO (inconclusive); the strictly-largest vote wins; any tie
      for first place resolves to NEEDS_INFO.

    Severity (only when validity is VALID, else NONE):
      demonstrating items vote with their severity band (NONE casts no
      vote); the band with the most votes wins; a tie resolves DOWN to
      the lowest tied band; no votes at all yields NONE.

    Component (over demonstrating items only):
      an item confirms when the component it points to matches the stated
      component (case/whitespace-insensitively) and dissents otherwise.
      CONFIRMED requires a strict majority of demonstrating items to
      confirm; WRONG requires a strict majority to dissent, and then the
      most-named dissenting component (ties: the first in evidence
      order) is recorded as the correction; anything else is UNVERIFIED.
    """
    votes = {_VAL_VALID: 0, _VAL_INVALID: 0, _VAL_NEEDS_INFO: 0}
    demonstrating = []
    for a in assessments:
        finding = a.get("finding")
        if finding == _F_DEMONSTRATES:
            votes[_VAL_VALID] += 1
            demonstrating.append(a)
        elif finding == _F_CONTRADICTS:
            votes[_VAL_INVALID] += 1
        else:
            votes[_VAL_NEEDS_INFO] += 1

    top = max(votes.values())
    winners = [k for k, v in votes.items() if v == top]
    validity = winners[0] if len(winners) == 1 else _VAL_NEEDS_INFO

    severity = _SEV_NONE
    if validity == _VAL_VALID:
        band_votes = {}
        for a in demonstrating:
            band = a.get("severity")
            if band in _SEV_RANK:
                band_votes[band] = band_votes.get(band, 0) + 1
        if band_votes:
            best = max(band_votes.values())
            tied = [b for b, v in band_votes.items() if v == best]
            severity = min(tied, key=lambda b: _SEV_RANK[b])

    component_verdict = _COMP_UNVERIFIED
    corrected = ""
    if demonstrating:
        stated_key = _norm_component(stated_component)
        confirms = 0
        dissent_names = []  # original-cased names, in evidence order
        for a in demonstrating:
            seen = str(a.get("component_seen", ""))
            if seen.strip() and _norm_component(seen) == stated_key:
                confirms += 1
            elif seen.strip():
                dissent_names.append(seen.strip())
        dissents = len(dissent_names)
        total = len(demonstrating)
        if confirms * 2 > total:
            component_verdict = _COMP_CONFIRMED
        elif dissents * 2 > total:
            component_verdict = _COMP_WRONG
            counts = {}
            for name in dissent_names:
                key = _norm_component(name)
                counts[key] = counts.get(key, 0) + 1
            best = max(counts.values())
            for name in dissent_names:
                if counts[_norm_component(name)] == best:
                    corrected = name
                    break

    return validity, severity, component_verdict, corrected


def _assessment_facts(assessments: list) -> tuple:
    """
    The per-evidence facts consensus pins: (demonstrates URL set,
    contradicts URL set, inconclusive URL set, {url: severity band} for
    demonstrating items). Notes and component name spellings are NOT
    pinned — they are display data; the derived verdict tuple (which is
    pinned) is where component judgments take effect.
    """
    demonstrates = {
        str(a.get("url"))
        for a in assessments if a.get("finding") == _F_DEMONSTRATES
    }
    contradicts = {
        str(a.get("url"))
        for a in assessments if a.get("finding") == _F_CONTRADICTS
    }
    inconclusive = {
        str(a.get("url"))
        for a in assessments if a.get("finding") == _F_INCONCLUSIVE
    }
    sev_votes = {
        str(a.get("url")): str(a.get("severity"))
        for a in assessments if a.get("finding") == _F_DEMONSTRATES
    }
    return demonstrates, contradicts, inconclusive, sev_votes


def _today_iso() -> str:
    return datetime.now().astimezone().date().isoformat()


class TriageVerdict(gl.Contract):
    # Persistent storage fields
    reports: TreeMap[str, Report]
    next_id: u256  # id the next submitted report will receive (ids start at 1)

    def __init__(self) -> None:
        # No constructor arguments: one deployment hosts any number of
        # reports, submitted afterwards via submit_report(). The explicit
        # __init__ is required by the current SDK schema loader.
        self.next_id = u256(1)

    # ------------------------------------------------------------------
    # Submission
    # ------------------------------------------------------------------

    @gl.public.write
    def submit_report(
        self,
        title: str,
        description: str,
        component: str,
        evidence_json: str,
    ) -> u256:
        """
        File a bug report: a title (5-120 chars), a description
        (20-2000 chars), the affected component's name, and 1-3 public
        evidence URLs (JSON list). Returns the sequential report id.
        The report starts OPEN; anyone may then call judge_report to run
        the consensus triage.
        """
        clean_title = title.strip() if isinstance(title, str) else ""
        if (
            len(clean_title) < _MIN_TITLE_CHARS
            or len(clean_title) > _MAX_TITLE_CHARS
        ):
            raise gl.vm.UserError(
                "Report title must be between 5 and 120 characters."
            )
        clean_desc = (
            description.strip() if isinstance(description, str) else ""
        )
        if (
            len(clean_desc) < _MIN_DESC_CHARS
            or len(clean_desc) > _MAX_DESC_CHARS
        ):
            raise gl.vm.UserError(
                "Report description must be between 20 and 2000 characters."
            )
        clean_component = (
            component.strip() if isinstance(component, str) else ""
        )
        if not clean_component or len(clean_component) > _MAX_COMPONENT_CHARS:
            raise gl.vm.UserError(
                "Component name must be between 1 and 80 characters."
            )

        raw_evidence = _parse_url_list(evidence_json)
        if len(raw_evidence) < 1 or len(raw_evidence) > _MAX_EVIDENCE:
            raise gl.vm.UserError(
                "Provide 1 to 3 evidence URLs as a JSON list."
            )
        evidence = []
        for url in raw_evidence:
            cleaned = _validate_url(url)
            if cleaned in evidence:
                raise gl.vm.UserError("Duplicate evidence URL.")
            evidence.append(cleaned)

        report_id = int(self.next_id)
        self.reports[str(report_id)] = Report(
            submitter=_addr_str(gl.message.sender_address),
            title=clean_title,
            description=clean_desc,
            component=clean_component,
            evidence_json=json.dumps(evidence),
            status=_RS_OPEN,
            validity="",
            severity="",
            component_verdict="",
            corrected_component="",
            assessments_json="[]",
            challenged=u256(0),
            created_at=_today_iso(),
        )
        self.next_id = u256(report_id + 1)
        return u256(report_id)

    # ------------------------------------------------------------------
    # Triage and challenge
    # ------------------------------------------------------------------

    @gl.public.write
    def judge_report(self, report_id: u256) -> None:
        """
        Run the validator-consensus triage of an OPEN report and store
        the agreed verdict. Anyone may call this; the outcome depends
        only on the report and its evidence.
        """
        report = self._get_report(int(report_id))
        if report.status != _RS_OPEN:
            raise gl.vm.UserError("Report is not open for triage.")
        evidence = json.loads(report.evidence_json)
        self._apply_triage(report, evidence)
        report.status = _RS_JUDGED
        self.reports[str(int(report_id))] = report

    @gl.public.write
    def challenge_report(
        self, report_id: u256, extra_evidence_json: str
    ) -> None:
        """
        Challenge a JUDGED report exactly once, with at least one NEW
        evidence URL not already attached to the report. The report is
        re-triaged over the combined evidence set; the verdict may flip.
        After the challenge triage the report is FINAL — no second
        challenge is possible.
        """
        report = self._get_report(int(report_id))
        if report.status != _RS_JUDGED:
            raise gl.vm.UserError("Only judged reports can be challenged.")

        raw_extra = _parse_url_list(extra_evidence_json)
        if len(raw_extra) < 1:
            raise gl.vm.UserError(
                "Provide at least 1 extra evidence URL as a JSON list."
            )
        existing = json.loads(report.evidence_json)
        extra = []
        for url in raw_extra:
            cleaned = _validate_url(url)
            if cleaned in existing or cleaned in extra:
                raise gl.vm.UserError(
                    "Challenge evidence must be new URLs "
                    "not already attached to the report."
                )
            extra.append(cleaned)
        combined = existing + extra
        if len(combined) > _MAX_COMBINED_EVIDENCE:
            raise gl.vm.UserError(
                "A report can carry at most 5 evidence URLs "
                "after a challenge."
            )

        self._apply_triage(report, combined)
        report.evidence_json = json.dumps(combined)
        report.challenged = u256(1)
        report.status = _RS_FINAL
        self.reports[str(int(report_id))] = report

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    @gl.public.view
    def get_report(self, report_id: u256) -> dict:
        r = self._get_report(int(report_id))
        return {
            "id": int(report_id),
            "submitter": r.submitter,
            "title": r.title,
            "description": r.description,
            "component": r.component,
            "evidence": json.loads(r.evidence_json),
            "status": r.status,
            "validity": r.validity,
            "severity": r.severity,
            "component_verdict": r.component_verdict,
            "corrected_component": r.corrected_component,
            "assessments": json.loads(r.assessments_json),
            "challenged": int(r.challenged) == 1,
            "created_at": r.created_at,
        }

    @gl.public.view
    def get_verdict(self, report_id: u256) -> dict:
        """
        The one-call integration point for other builders: the triage
        verdict of a judged report as a dict — validity (VALID / INVALID
        / NEEDS_INFO), severity band, component verdict and, when the
        component was WRONG, the corrected component name. All verdict
        fields are "" while the report is still OPEN.
        """
        r = self._get_report(int(report_id))
        return {
            "validity": r.validity,
            "severity": r.severity,
            "component_verdict": r.component_verdict,
            "corrected_component": r.corrected_component,
            "status": r.status,
        }

    @gl.public.view
    def get_report_count(self) -> u256:
        return u256(int(self.next_id) - 1)

    @gl.public.view
    def list_report_ids_by_status(self, status: str) -> list[str]:
        """All report ids (as strings, in submission order) with `status`."""
        if status not in (_RS_OPEN, _RS_JUDGED, _RS_FINAL):
            raise gl.vm.UserError("Unknown report status.")
        ids = []
        for report_id in range(1, int(self.next_id)):
            if self.reports[str(report_id)].status == status:
                ids.append(str(report_id))
        return ids

    # ------------------------------------------------------------------
    # Internal helpers (deterministic)
    # ------------------------------------------------------------------

    def _get_report(self, report_id: int) -> Report:
        if str(report_id) not in self.reports:
            raise gl.vm.UserError("Unknown report id.")
        return self.reports[str(report_id)]

    def _apply_triage(self, report: Report, evidence: list) -> None:
        """Run consensus over `evidence` and store verdict + audit trail."""
        result = _parse_json_dict(
            self._evaluate_report(
                report.title,
                report.description,
                report.component,
                evidence,
            )
        )
        assessments = result.get("assessments")
        if not isinstance(assessments, list) or not assessments:
            # Defensive fallback: a malformed evaluation counts every
            # evidence item as inconclusive, which the gate maps to
            # NEEDS_INFO with severity NONE.
            assessments = [
                {
                    "url": url,
                    "finding": _F_INCONCLUSIVE,
                    "severity": _SEV_NONE,
                    "component_seen": "",
                    "note": "",
                }
                for url in evidence
            ]
        report.assessments_json = json.dumps(assessments, sort_keys=True)
        (
            report.validity,
            report.severity,
            report.component_verdict,
            report.corrected_component,
        ) = _derive_verdict(assessments, report.component)

    # ------------------------------------------------------------------
    # Non-deterministic core: report evaluation under consensus
    # ------------------------------------------------------------------

    def _evaluate_report(
        self,
        title: str,
        description: str,
        component: str,
        evidence: list,
    ) -> str:
        """
        Triage one report against its evidence.

        Equivalence rule (the heart of this primitive): the leader
        fetches every evidence item and asks an LLM to assess each one —
        what it shows about the reported bug (demonstrates / contradicts
        / inconclusive), the severity band of the bug it demonstrates,
        and the component the item itself points to. Each validator
        *independently re-fetches and re-assesses*, and the leader's
        result is accepted only if:

          1. the gate-derived verdict tuples are identical (validity,
             severity, component verdict, corrected component), and
          2. the sets of evidence classified as demonstrating,
             contradicting and inconclusive are identical, and
          3. the per-evidence severity votes of demonstrating items are
             identical.

        Assessment notes are deliberately NOT compared — wording differs
        between models; verdicts and per-evidence facts are what
        downstream contracts consume, so those are what consensus pins
        down. The verdict itself comes from the deterministic gate
        (`_derive_verdict`) applied to the assessments on both sides, so
        an LLM that declares "VALID / CRITICAL" while its own
        assessments demonstrate nothing produces a stored NEEDS_INFO,
        not a stored false verdict.
        """

        def judge() -> str:
            pages = []
            for url in evidence:
                try:
                    content = gl.nondet.web.render(url, mode="text") or ""
                except Exception:
                    content = ""
                pages.append(
                    "<evidence url=\"" + url + "\">\n"
                    + content[:_MAX_EVIDENCE_CHARS]
                    + "\n</evidence>"
                )

            task = f"""
You are a bug-report triage analyst for a security bounty platform.
Assess what each evidence item below actually shows about the reported
bug. Judge the evidence, not the report's confidence: a report is only
as good as what its evidence demonstrates.

### Report
Title: {title}
Stated affected component: {component}
Description: {description}

### Evidence fetched from the submitted URLs
{chr(10).join(pages)}

### Your task
For EACH evidence item, decide from its content alone:
- "demonstrates": the item shows the reported bug actually occurring
  (a working proof-of-concept, a failing test, a trace, a reproduction).
- "contradicts": the item shows the reported behaviour is expected,
  already fixed, or does not occur.
- "inconclusive": the item does not settle the question, is unrelated,
  or could not be read.
For a "demonstrates" item, also give:
- "severity": how severe the demonstrated bug is — "CRITICAL", "HIGH",
  "MEDIUM" or "LOW" (fund loss or takeover is CRITICAL/HIGH; a crash,
  wrong result or denial of service is MEDIUM; cosmetic issues are LOW).
- "component_seen": the component the evidence itself implicates (copy
  the name the evidence uses; if it clearly implicates the stated
  component, repeat the stated component name).
For other findings use "severity": "NONE" and your best "component_seen"
(or an empty string). Always add a one-sentence "note" saying what the
item shows.

### Output format (valid JSON only, no other text)
{{
    "assessments": [
        {{"url": "<evidence url>", "finding": "demonstrates", "severity": "HIGH", "component_seen": "<component>", "note": "..."}},
        {{"url": "<evidence url>", "finding": "inconclusive", "severity": "NONE", "component_seen": "", "note": "..."}}
    ]
}}
"""
            parsed = _parse_json_dict(gl.nondet.exec_prompt(task))
            raw = parsed.get("assessments", [])
            by_url = {}
            if isinstance(raw, list):
                for entry in raw:
                    if isinstance(entry, dict) and "url" in entry:
                        by_url[str(entry.get("url"))] = entry

            assessments = []
            for url in evidence:
                entry = by_url.get(url, {})
                finding = str(entry.get("finding", "")).lower()
                if finding not in (
                    _F_DEMONSTRATES,
                    _F_CONTRADICTS,
                    _F_INCONCLUSIVE,
                ):
                    finding = _F_INCONCLUSIVE
                if finding == _F_DEMONSTRATES:
                    band = str(entry.get("severity", "")).upper()
                    if band not in _SEV_BANDS:
                        band = _SEV_NONE
                    seen = str(entry.get("component_seen", "")).strip()
                    seen = seen[:_MAX_COMPONENT_CHARS]
                else:
                    # Deterministic normalization: severity votes and
                    # component judgments only count from items that
                    # demonstrate the bug.
                    band = _SEV_NONE
                    seen = ""
                note = str(entry.get("note", ""))[:_MAX_NOTE_CHARS]
                assessments.append(
                    {
                        "url": url,
                        "finding": finding,
                        "severity": band,
                        "component_seen": seen,
                        "note": note,
                    }
                )
            validity, severity, comp_verdict, corrected = _derive_verdict(
                assessments, component
            )
            return json.dumps(
                {
                    "validity": validity,
                    "severity": severity,
                    "component_verdict": comp_verdict,
                    "corrected_component": corrected,
                    "assessments": assessments,
                },
                sort_keys=True,
            )

        def validator(leader_result: gl.vm.Result) -> bool:
            if not isinstance(leader_result, gl.vm.Return):
                return False
            leader = _parse_json_dict(leader_result.calldata)
            if not leader or "assessments" not in leader:
                return False
            try:
                mine = _parse_json_dict(judge())
            except Exception:
                return False
            for field in (
                "validity",
                "severity",
                "component_verdict",
                "corrected_component",
            ):
                if leader.get(field) != mine.get(field):
                    return False
            leader_facts = _assessment_facts(leader.get("assessments", []))
            my_facts = _assessment_facts(mine.get("assessments", []))
            return leader_facts == my_facts

        return str(gl.vm.run_nondet_unsafe(judge, validator))
