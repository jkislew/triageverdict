"""
Direct-mode tests for the TriageVerdict contract.

Run from the project root:
    .venv/bin/python -m pytest tests/ -v

Direct mode executes the contract in-process (genlayer-test). Web fetches and
LLM calls are mocked; `direct_vm.run_validator()` replays the captured
validator function so the equivalence rule itself is tested, not just the
leader's outcome.
"""

import json

import pytest

CONTRACT = "contracts/triage_verdict.py"

TITLE = "Vault withdraw reentrancy drains user funds"
DESC = (
    "The Vault contract's withdraw function sends ether before updating "
    "the caller's balance, so an attacker contract can re-enter withdraw "
    "and drain the vault repeatedly in a single transaction."
)
COMPONENT = "Vault"

URL_POC = "https://poc-a.example.com/vault-drain"
URL_ISSUE = "https://issues-b.example.com/report-thread"
URL_LOG = "https://logs-c.example.com/failing-test"

BODY_POC = (
    "Proof of concept: an attacker contract calling withdraw in its "
    "receive hook drained 10 test ether from the vault in one transaction."
)
BODY_ISSUE = (
    "Maintainer reply: we cannot reproduce this; the balance is updated "
    "before the call in the current release and the report looks stale."
)
BODY_LOG = (
    "CI log: test_withdraw_reentrancy FAILED - vault balance after attack "
    "was 0, expected 90. Reproduction script attached to the run."
)


def _a(url, finding, severity="NONE", seen="", note="evidence note"):
    return {
        "url": url,
        "finding": finding,
        "severity": severity,
        "component_seen": seen,
        "note": note,
    }


DEMO_HIGH_JSON = json.dumps(
    {"assessments": [_a(URL_POC, "demonstrates", "HIGH", "Vault")]}
)
CONTRA_JSON = json.dumps(
    {"assessments": [_a(URL_ISSUE, "contradicts")]}
)
INCONC_JSON = json.dumps(
    {"assessments": [_a(URL_LOG, "inconclusive")]}
)
# Two demonstrating items outvote one contradicting item (majority gate);
# the severity votes tie HIGH/MEDIUM and must resolve DOWN to MEDIUM.
MAJORITY_JSON = json.dumps(
    {
        "assessments": [
            _a(URL_POC, "demonstrates", "HIGH", "Vault"),
            _a(URL_LOG, "demonstrates", "MEDIUM", "Vault"),
            _a(URL_ISSUE, "contradicts"),
        ]
    }
)
# Severity majority: HIGH has two votes, CRITICAL one -> HIGH wins.
SEV_MAJORITY_JSON = json.dumps(
    {
        "assessments": [
            _a(URL_POC, "demonstrates", "CRITICAL", "Vault"),
            _a(URL_LOG, "demonstrates", "HIGH", "Vault"),
            _a(URL_ISSUE, "demonstrates", "HIGH", "Vault"),
        ]
    }
)
# One demonstrates, one contradicts: validity tie -> NEEDS_INFO.
TIE_JSON = json.dumps(
    {
        "assessments": [
            _a(URL_POC, "demonstrates", "HIGH", "Vault"),
            _a(URL_ISSUE, "contradicts"),
        ]
    }
)
# Both demonstrating items implicate a different component than stated.
WRONG_COMP_JSON = json.dumps(
    {
        "assessments": [
            _a(URL_POC, "demonstrates", "HIGH", "Router"),
            _a(URL_LOG, "demonstrates", "MEDIUM", "Router"),
        ]
    }
)
# Demonstrating items split on the component: no strict majority either way.
SPLIT_COMP_JSON = json.dumps(
    {
        "assessments": [
            _a(URL_POC, "demonstrates", "HIGH", "Vault"),
            _a(URL_LOG, "demonstrates", "HIGH", "Router"),
        ]
    }
)
# The LLM *declares* VALID/CRITICAL but its own assessments demonstrate
# nothing: the deterministic gate must store NEEDS_INFO / NONE.
GATE_JSON = json.dumps(
    {
        "validity": "VALID",
        "severity": "CRITICAL",
        "assessments": [_a(URL_POC, "inconclusive")],
    }
)
# Challenge re-triage: the PoC still demonstrates, but two contradicting
# items now outvote it -> INVALID.
CHALLENGE_JSON = json.dumps(
    {
        "assessments": [
            _a(URL_POC, "demonstrates", "HIGH", "Vault"),
            _a(URL_ISSUE, "contradicts"),
            _a(URL_LOG, "contradicts"),
        ]
    }
)
# A validator-side re-assessment that finds the PoC contradicting.
CONTRA_POC_JSON = json.dumps(
    {"assessments": [_a(URL_POC, "contradicts")]}
)


def deploy(direct_deploy):
    return direct_deploy(CONTRACT)


def add_report(direct_vm, contract, sender, evidence):
    with direct_vm.prank(sender):
        return contract.submit_report(
            TITLE, DESC, COMPONENT, json.dumps(evidence)
        )


def mock_all_evidence(direct_vm, llm_response):
    direct_vm.mock_web(
        r"poc-a\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_POC},
    )
    direct_vm.mock_web(
        r"issues-b\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_ISSUE},
    )
    direct_vm.mock_web(
        r"logs-c\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_LOG},
    )
    direct_vm.mock_llm(r"bug-report triage analyst", llm_response)


def judged_valid(direct_vm, direct_deploy, direct_alice):
    """A report with the PoC as evidence, triaged VALID/HIGH. Returns it."""
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC])
    mock_all_evidence(direct_vm, DEMO_HIGH_JSON)
    contract.judge_report(1)
    return contract


# ---------------------------------------------------------------------------
# Submission and views
# ---------------------------------------------------------------------------

def test_submit_and_views(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = deploy(direct_deploy)

    first = add_report(direct_vm, contract, direct_alice, [URL_POC])
    second = add_report(direct_vm, contract, direct_bob, [URL_POC, URL_ISSUE])
    assert first == 1
    assert second == 2  # sequential ids
    assert contract.get_report_count() == 2

    report = contract.get_report(1)
    assert report["submitter"]
    assert report["title"] == TITLE
    assert report["description"] == DESC
    assert report["component"] == COMPONENT
    assert report["evidence"] == [URL_POC]
    assert report["status"] == "OPEN"
    assert report["validity"] == ""
    assert report["severity"] == ""
    assert report["component_verdict"] == ""
    assert report["assessments"] == []
    assert report["challenged"] is False

    # Different submitters are recorded per report.
    assert contract.get_report(2)["submitter"] != report["submitter"]

    verdict = contract.get_verdict(1)
    assert verdict["validity"] == ""  # not triaged yet
    assert verdict["status"] == "OPEN"
    assert contract.list_report_ids_by_status("OPEN") == ["1", "2"]
    assert contract.list_report_ids_by_status("JUDGED") == []
    assert contract.list_report_ids_by_status("FINAL") == []


def test_submit_validation(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)

    with direct_vm.prank(direct_alice):
        with direct_vm.expect_revert("title must be between 5 and 120"):
            contract.submit_report(
                "bug", DESC, COMPONENT, json.dumps([URL_POC])
            )
        with direct_vm.expect_revert("description must be between 20"):
            contract.submit_report(
                TITLE, "too short", COMPONENT, json.dumps([URL_POC])
            )
        with direct_vm.expect_revert("Component name must be"):
            contract.submit_report(
                TITLE, DESC, "   ", json.dumps([URL_POC])
            )
        with direct_vm.expect_revert("1 to 3 evidence URLs"):
            contract.submit_report(TITLE, DESC, COMPONENT, json.dumps([]))
        with direct_vm.expect_revert("1 to 3 evidence URLs"):
            contract.submit_report(
                TITLE,
                DESC,
                COMPONENT,
                json.dumps(
                    [URL_POC, URL_ISSUE, URL_LOG, "https://x.example.com/y"]
                ),
            )
        with direct_vm.expect_revert("http(s) URLs"):
            contract.submit_report(
                TITLE, DESC, COMPONENT, json.dumps(["not-a-url"])
            )
        with direct_vm.expect_revert("Duplicate evidence"):
            contract.submit_report(
                TITLE, DESC, COMPONENT, json.dumps([URL_POC, URL_POC])
            )

    assert contract.get_report_count() == 0


# ---------------------------------------------------------------------------
# Consensus triage outcomes
# ---------------------------------------------------------------------------

def test_valid_triage_stored(
    direct_vm, direct_deploy, direct_alice, direct_charlie
):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC])

    mock_all_evidence(direct_vm, DEMO_HIGH_JSON)
    with direct_vm.prank(direct_charlie):  # anyone may trigger the triage
        contract.judge_report(1)

    report = contract.get_report(1)
    assert report["status"] == "JUDGED"
    assert report["validity"] == "VALID"
    assert report["severity"] == "HIGH"
    assert report["component_verdict"] == "CONFIRMED"
    assert report["corrected_component"] == ""
    assert len(report["assessments"]) == 1
    assert report["assessments"][0]["finding"] == "demonstrates"
    assert report["assessments"][0]["severity"] == "HIGH"

    verdict = contract.get_verdict(1)
    assert verdict == {
        "validity": "VALID",
        "severity": "HIGH",
        "component_verdict": "CONFIRMED",
        "corrected_component": "",
        "status": "JUDGED",
    }
    assert contract.list_report_ids_by_status("OPEN") == []
    assert contract.list_report_ids_by_status("JUDGED") == ["1"]

    # The captured validator, independently re-fetching and re-assessing,
    # agrees with the leader's verdict tuple and per-evidence facts.
    assert direct_vm.run_validator() is True


def test_invalid_triage_stored(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_ISSUE])

    mock_all_evidence(direct_vm, CONTRA_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    assert report["status"] == "JUDGED"
    assert report["validity"] == "INVALID"
    assert report["severity"] == "NONE"
    # Nothing demonstrated the bug, so the component stays unverified.
    assert report["component_verdict"] == "UNVERIFIED"
    assert report["assessments"][0]["finding"] == "contradicts"


def test_inconclusive_needs_info(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_LOG])

    mock_all_evidence(direct_vm, INCONC_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    assert report["validity"] == "NEEDS_INFO"
    assert report["severity"] == "NONE"
    assert report["assessments"][0]["finding"] == "inconclusive"


def test_majority_valid_despite_contradiction(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    add_report(
        direct_vm, contract, direct_alice, [URL_POC, URL_LOG, URL_ISSUE]
    )

    mock_all_evidence(direct_vm, MAJORITY_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    # 2 demonstrates vs 1 contradicts: majority rules -> VALID (this is
    # the deliberate difference from a unanimity-over-sources gate).
    assert report["validity"] == "VALID"
    # Severity votes tie HIGH/MEDIUM at one each -> resolves DOWN.
    assert report["severity"] == "MEDIUM"
    assert report["component_verdict"] == "CONFIRMED"
    findings = {a["url"]: a["finding"] for a in report["assessments"]}
    assert findings == {
        URL_POC: "demonstrates",
        URL_LOG: "demonstrates",
        URL_ISSUE: "contradicts",
    }


def test_severity_majority_band(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_report(
        direct_vm, contract, direct_alice, [URL_POC, URL_LOG, URL_ISSUE]
    )

    mock_all_evidence(direct_vm, SEV_MAJORITY_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    assert report["validity"] == "VALID"
    # HIGH has two severity votes, CRITICAL one -> the majority band wins.
    assert report["severity"] == "HIGH"


def test_validity_tie_resolves_needs_info(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC, URL_ISSUE])

    mock_all_evidence(direct_vm, TIE_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    # 1 demonstrates vs 1 contradicts: tie for first -> NEEDS_INFO, and
    # severity is only meaningful for VALID reports.
    assert report["validity"] == "NEEDS_INFO"
    assert report["severity"] == "NONE"


def test_component_wrong_with_correction(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC, URL_LOG])

    mock_all_evidence(direct_vm, WRONG_COMP_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    assert report["validity"] == "VALID"
    # Both demonstrating items implicate the Router, not the stated Vault.
    assert report["component_verdict"] == "WRONG"
    assert report["corrected_component"] == "Router"


def test_component_split_unverified(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC, URL_LOG])

    mock_all_evidence(direct_vm, SPLIT_COMP_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    assert report["validity"] == "VALID"
    # 1 confirm vs 1 dissent among demonstrating items: no strict
    # majority either way -> UNVERIFIED, no correction recorded.
    assert report["component_verdict"] == "UNVERIFIED"
    assert report["corrected_component"] == ""


def test_gate_ignores_declared_verdict(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC])

    # The LLM declares VALID/CRITICAL at the top level but its own
    # per-evidence assessment demonstrates nothing: the deterministic
    # gate derives NEEDS_INFO / NONE from the assessments alone.
    mock_all_evidence(direct_vm, GATE_JSON)
    contract.judge_report(1)

    report = contract.get_report(1)
    assert report["validity"] == "NEEDS_INFO"
    assert report["severity"] == "NONE"
    assert report["status"] == "JUDGED"


def test_validator_disagrees_when_its_assessments_differ(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC])

    mock_all_evidence(direct_vm, DEMO_HIGH_JSON)
    contract.judge_report(1)
    assert contract.get_verdict(1)["validity"] == "VALID"

    # The validator node fetches the same evidence but its assessor
    # finds it contradicting: verdict tuple and facts differ -> the
    # equivalence rule rejects the leader's result.
    direct_vm.clear_mocks()
    mock_all_evidence(direct_vm, CONTRA_POC_JSON)
    assert direct_vm.run_validator() is False


# ---------------------------------------------------------------------------
# Challenge flow
# ---------------------------------------------------------------------------

def test_challenge_flips_verdict_and_finalizes(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = judged_valid(direct_vm, direct_deploy, direct_alice)
    assert contract.get_verdict(1)["validity"] == "VALID"

    direct_vm.clear_mocks()
    mock_all_evidence(direct_vm, CHALLENGE_JSON)
    with direct_vm.prank(direct_bob):  # anyone may challenge
        contract.challenge_report(1, json.dumps([URL_ISSUE, URL_LOG]))

    report = contract.get_report(1)
    assert report["status"] == "FINAL"
    # Two contradicting items now outvote the one demonstrating item.
    assert report["validity"] == "INVALID"
    assert report["severity"] == "NONE"
    assert report["evidence"] == [URL_POC, URL_ISSUE, URL_LOG]
    assert report["challenged"] is True
    assert contract.list_report_ids_by_status("FINAL") == ["1"]
    assert contract.list_report_ids_by_status("JUDGED") == []


def test_second_challenge_rejected(direct_vm, direct_deploy, direct_alice):
    contract = judged_valid(direct_vm, direct_deploy, direct_alice)
    direct_vm.clear_mocks()
    mock_all_evidence(direct_vm, CHALLENGE_JSON)
    contract.challenge_report(1, json.dumps([URL_ISSUE, URL_LOG]))
    assert contract.get_report(1)["status"] == "FINAL"

    with direct_vm.expect_revert("Only judged reports"):
        contract.challenge_report(1, json.dumps([URL_POC]))


def test_challenge_requires_a_new_url(direct_vm, direct_deploy, direct_alice):
    contract = judged_valid(direct_vm, direct_deploy, direct_alice)

    # Evidence already attached to the report does not count as new.
    with direct_vm.expect_revert("must be new URLs"):
        contract.challenge_report(1, json.dumps([URL_POC]))
    # No evidence at all is not a challenge.
    with direct_vm.expect_revert("at least 1 extra evidence"):
        contract.challenge_report(1, json.dumps([]))
    # Malformed entries are rejected before any triage runs.
    with direct_vm.expect_revert("http(s) URLs"):
        contract.challenge_report(1, json.dumps(["not-a-url"]))

    report = contract.get_report(1)
    assert report["status"] == "JUDGED"  # untouched by the failed challenges
    assert report["challenged"] is False


def test_challenge_open_report_rejected(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_report(direct_vm, contract, direct_alice, [URL_POC])

    with direct_vm.expect_revert("Only judged reports"):
        contract.challenge_report(1, json.dumps([URL_ISSUE]))


# ---------------------------------------------------------------------------
# Judge guards
# ---------------------------------------------------------------------------

def test_judge_guards(direct_vm, direct_deploy, direct_alice):
    contract = judged_valid(direct_vm, direct_deploy, direct_alice)

    # A judged report cannot be triaged again.
    with direct_vm.expect_revert("not open for triage"):
        contract.judge_report(1)

    # Unknown ids are rejected everywhere.
    with direct_vm.expect_revert("Unknown report id"):
        contract.judge_report(999)
    with direct_vm.expect_revert("Unknown report id"):
        contract.get_report(999)
    with direct_vm.expect_revert("Unknown report id"):
        contract.get_verdict(999)
