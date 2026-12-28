import re
import unittest
from unittest.mock import patch

import mcp_server
from tools.mcp_adapter import fineract_client

LOAN = (mcp_server.approve_disburse_loan, {"loanId": 8}, "disburse")
SAVINGS = (mcp_server.approve_activate_savings, {"accountId": 8}, "activate")

REFUSED = "Validation Error: the date is a holiday."
LOST = "Read timed out."

# What an error says is read part by part, so that any wording is fine.
STATE = re.compile(
    r"\b((is|are|was|were|been|now|already|still|remains) (\w+ ){0,2}|(loan|account|record|it) (\S+ ){0,2})"
    r"(approved|active|activated|disbursed)\b"
)
APPROVED = re.compile(
    r"\bapproved\b|\bapproval( \S+){0,5} (went|worked|succeeded|successful|done|complete|completed)\b"
)
NOT_APPROVED = re.compile(
    r"(\b(not|never|neither|nor|cannot|only|failed to|unable to)|n't)"
    r"( (yet|be|been|being|get|got|even|actually|currently|fully|successfully))* approv"
)
UNSURE = re.compile(
    r"\b(whether|if|may|might|could|cannot|check|verify|confirm|unknown|unclear|uncertain|unsure"
    r"|perhaps|possibly|either|or|not (known|clear|sure|certain))\b|n't"
)


def get_parts(error):
    """The parts of the sentences, without the names of tools and what the bank said."""
    text = error.replace(REFUSED, ".").replace(LOST, ".").lower()
    text = re.sub(r"\w+_\w+|\B'|'\B|[\"`#*()]", " ", text)
    parts = re.split(r"[.;:!?\n]+|,? (?:but|however|although|though) ", text)
    return [" ".join(part.replace(",", " , ").split()) for part in parts]


def says_approved(error):
    return any(APPROVED.search(part) and not NOT_APPROVED.search(part) for part in get_parts(error))


def get_claims(error):
    """Where it says for certain in which state the record is."""
    return [
        part
        for part in get_parts(error)
        if (STATE.search(part) or APPROVED.search(part)) and not UNSURE.search(part)
    ]


class Bank:
    """Fineract with one record, whose second step can fail."""

    def __init__(self, status, second_step="works"):
        self.status, self.second_step = status, second_step
        self.steps = []

    def get(self, endpoint, *_, **__):
        if self.status is None:
            return {"error": "Connection timed out."}
        return {"id": 8, "status": {"value": self.status}}

    def post(self, endpoint, *_, **__):
        step = endpoint.partition("command=")[2]
        self.steps.append(step)
        if step == "approve":
            self.status = "Approved"
            return {"resourceId": 8}
        if self.second_step == "refused":
            return {"error": REFUSED}
        self.status = "Active"
        if self.second_step == "done, answer lost":
            return {"error": LOST}
        if self.second_step == "nobody knows":
            self.status = None
            return {"error": LOST}
        return {"resourceId": 8}


class Check(unittest.TestCase):
    def use(self, bank, case):
        tool, arguments, _ = case
        with (
            patch.object(fineract_client, "execute_get", side_effect=bank.get),
            patch.object(fineract_client, "execute_post", side_effect=bank.post),
        ):
            try:
                return getattr(tool, "fn", tool)(**arguments)
            except Exception as error:
                return {"error": str(error)}

    def test_both_steps_are_done(self):
        for case in (LOAN, SAVINGS):
            bank = Bank("Submitted and pending approval")
            self.assertNotIn("error", self.use(bank, case))
            self.assertEqual(bank.steps, ["approve", case[2]])

    def test_the_error_says_why_the_second_step_failed(self):
        for case in (LOAN, SAVINGS):
            bank = Bank("Submitted and pending approval", "refused")
            self.assertIn("the date is a holiday", self.use(bank, case)["error"])

    def test_the_error_says_that_the_record_was_approved(self):
        for case in (LOAN, SAVINGS):
            bank = Bank("Submitted and pending approval", "refused")
            error = self.use(bank, case)["error"]
            self.assertTrue(says_approved(error), error)

    def test_calling_again_only_does_the_second_step(self):
        for case in (LOAN, SAVINGS):
            bank = Bank("Approved")
            self.assertNotIn("error", self.use(bank, case))
            self.assertEqual(bank.steps, [case[2]])

    def test_success_if_only_the_answer_was_lost(self):
        for case in (LOAN, SAVINGS):
            for status in ("Submitted and pending approval", "Approved"):
                bank = Bank(status, "done, answer lost")
                self.assertNotIn("error", self.use(bank, case))

    def test_the_original_error_if_nobody_knows_the_state(self):
        for case in (LOAN, SAVINGS):
            bank = Bank("Submitted and pending approval", "nobody knows")
            self.assertIn("Read timed out", self.use(bank, case)["error"])

    def test_no_claim_if_nobody_knows_the_state(self):
        for case in (LOAN, SAVINGS):
            bank = Bank("Submitted and pending approval", "nobody knows")
            error = self.use(bank, case)["error"]
            self.assertEqual(get_claims(error), [], error)

    def test_other_records_are_refused_before_any_change(self):
        for case in (LOAN, SAVINGS):
            for status in ("Active", "Rejected", "Closed"):
                bank = Bank(status)
                self.assertTrue(self.use(bank, case).get("error"))
                self.assertEqual(bank.steps, [])


if __name__ == "__main__":
    unittest.main()
