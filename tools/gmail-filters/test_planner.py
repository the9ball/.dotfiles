"""Synthetic query, aggregation and rewrite regression tests."""

import unittest

from planner import plan, registered, rewrite

ADDRESS = "a@example.com"


def entry(**properties):
    """Make an export entry with a stable ID."""
    return {"id": "filter-1", "properties": properties}


def run_plan(filters, *values):
    """Plan synthetic specifications for one recipient."""
    return plan(filters, {ADDRESS: [("Sample", value) for value in values]}, "example.com")


class PlannerTests(unittest.TestCase):
    """Exercise recipient grammar and all principal decision branches."""

    def test_recipient_tokens(self):
        """Accept positive recipient arguments and reject references and negation."""
        for query in (f"to:{ADDRESS}", f'to:"{ADDRESS}"', f"to:({ADDRESS})",
                      f"to:{{{ADDRESS} OR b@example.com}}", f"(to:{ADDRESS})"):
            self.assertTrue(registered({"hasTheWord": query}, ADDRESS), query)
        for query in (ADDRESS, f"from:{ADDRESS}", f"subject:{ADDRESS}",
                      f"-to:{ADDRESS}", f"-(to:{ADDRESS})", f"to:(-{ADDRESS})",
                      f"to:{ADDRESS}.invalid", f"to:({ADDRESS}", f'"to:{ADDRESS}"'):
            self.assertFalse(registered({"hasTheWord": query}, ADDRESS), query)

    def test_decisions(self):
        """Check new, unset, excluded, referenced, done, conflict and ambiguity outcomes."""
        cases = [([], [""], "UNSET"), ([], ["-"], "EXCLUDED"),
                 ([], ["Sample"], "NEW_LABEL"), ([], ["-", "Sample"], "CONFLICT"),
                 ([], ["Sample", "Sample | subject:Ticket"], "CONFLICT"),
                 ([entry(subject=ADDRESS)], [""], "REFERENCED"),
                 ([entry(to=ADDRESS)], [""], "DONE"),
                 ([entry(label="Sample", to=ADDRESS)], ["Sample"], "DONE"),
                 ([entry(label="Sample", to="b@example.invalid")] * 2,
                  ["Sample"], "AMBIGUOUS_LABEL"),
                 ([entry(label="Sample", doesNotHaveTheWord=ADDRESS)],
                  ["Sample"], "UNSUPPORTED_FILTER"),
                 ([entry(label="Sample", hasTheWord=f"to:{ADDRESS} -to:{ADDRESS}")],
                  ["Sample"], "UNSUPPORTED_FILTER")]
        for filters, values, expected in cases:
            self.assertEqual(run_plan(filters, *values)[1][0][2], expected)

    def test_rewrite_and_repeat(self):
        """Keep original actions and avoid growth when adding another recipient."""
        original = [entry(label="Sample", subject="Ticket", shouldArchive="true")]
        updated, decisions = run_plan(original, "Sample | subject:Ticket")
        self.assertEqual(decisions[0][2], "ADDED")
        self.assertEqual(updated[0]["properties"].get("shouldArchive"), "true")
        self.assertEqual(run_plan(updated, "Sample | subject:Ticket")[0], updated)
        first = updated[0]["properties"]["hasTheWord"]
        second = rewrite(updated[0]["properties"], ["to:(b@example.com)"])["hasTheWord"]
        self.assertEqual(second, first + " OR to:(b@example.com)")

    def test_aggregation_and_conditional_new(self):
        """Aggregate before decisions and retain every distinct condition."""
        values = ("", "Sample | 日本語", "Sample | subject:Ticket")
        forward = run_plan([], *values)
        self.assertEqual(forward, run_plan([], *reversed(values)))
        query = forward[0][0]["properties"]["hasTheWord"]
        self.assertIn("日本語", query)
        self.assertIn("subject:Ticket", query)

    def test_review_query_regressions(self):
        """Fail closed on incomplete operators and operators inside subject arguments."""
        for query in (f"to:{ADDRESS} OR", f"OR to:{ADDRESS}",
                      f"subject:(to:{ADDRESS})", f"from:{{to:{ADDRESS}}}"):
            self.assertFalse(registered({"hasTheWord": query}, ADDRESS))
        self.assertTrue(registered({"hasTheWord": "to:alpha-beta@example.com"},
                                   "alpha-beta@example.com"))

    def test_done_without_rewrite(self):
        """An already registered recipient needs no rewrite, while explicit denial still wins."""
        filters = [entry(label="Sample", to=ADDRESS, doesNotHaveTheWord="other")]
        self.assertEqual(run_plan(filters, "Sample")[1][0][2], "DONE")

    def test_flatten_requires_single_group(self):
        """Wrap multiple old groups before joining an additional clause."""
        for query in ("(subject:One) (subject:Two)", "(subject:One) AND (subject:Two)"):
            result = rewrite({"hasTheWord": query}, [f"to:({ADDRESS})"])
            self.assertEqual(result["hasTheWord"], f"(({query})) OR to:({ADDRESS})")

    def test_domain_selection_and_defaults(self):
        """Choose the unique same-domain filter while retaining defaults and actions."""
        filters = [entry(label="Sample", to="old@example.com", subject="Ticket",
                         sizeOperator="s_sl", sizeUnit="s_smb", shouldArchive="true"),
                   entry(label="Sample", to="old@example.invalid")]
        output, decisions = run_plan(filters, "Sample")
        self.assertEqual(decisions[0][2], "ADDED")
        self.assertEqual(output[1], filters[1])
        properties = output[0]["properties"]
        self.assertEqual(properties.get("sizeUnit"), "s_smb")
        self.assertEqual(properties.get("shouldArchive"), "true")
        self.assertIn("subject:(Ticket)", properties["hasTheWord"])

    def test_labels_are_not_queries(self):
        """Accept search-operator words as ordinary balanced label names."""
        for label in ("OR", "Sample OR", "AND", "ラベル"):
            output, decisions = run_plan([], label)
            self.assertEqual(decisions[0][2], "NEW_LABEL")
            self.assertEqual(output[0]["properties"]["label"], label)

    def test_unrelated_unsupported_candidate(self):
        """Select the sole domain recipient without rejecting an unrelated filter."""
        filters = [entry(label="Sample", to="b@example.com"),
                   entry(label="Sample", subject="Other", doesNotHaveTheWord="Other")]
        output, decisions = run_plan(filters, "Sample")
        self.assertEqual(decisions[0][2], "ADDED")
        self.assertEqual(output[1], filters[1])

    def test_complete_aggregation_matrix(self):
        """Cover empty overrides, multiple conditions, multiple labels and exclusions."""
        for values, codes in ((["", "Sample"], ["NEW_LABEL"]),
                              (["", "-"], ["EXCLUDED"]),
                              (["Sample | One", "Sample | Two"], ["NEW_LABEL", "NEW_LABEL"]),
                              (["Sample", "Other"], ["NEW_LABEL", "NEW_LABEL"])):
            output, decisions = run_plan([], *values)
            self.assertEqual(sorted(row[2] for row in decisions), codes)
            self.assertEqual(run_plan([], *reversed(values)), (output, decisions))
        output, decisions = run_plan([entry(label="Sample", to="b@example.com")],
                                     "Other", "Sample")
        self.assertEqual({row[2] for row in decisions}, {"NEW_LABEL", "ADDED"})

    def test_preservation_and_two_changes(self):
        """Preserve untouched order and metadata and flatten successive new-label additions."""
        original = [entry(label="Other", subject="Unchanged"),
                    {"id": "second", "properties": {"label": "Else", "unknown": "value"}}]
        first, _ = run_plan(original, "日本語 | subject:予約")
        self.assertEqual(first[:2], original)
        second, _ = plan(first, {"b@example.com": [("Sample", "日本語 | subject:予約")]},
                         "example.com")
        third, _ = plan(second, {"c@example.com": [("Sample", "日本語 | subject:予約")]},
                        "example.com")
        self.assertEqual(third[-1]["properties"]["hasTheWord"],
                         second[-1]["properties"]["hasTheWord"] +
                         " OR (to:(c@example.com) (subject:予約))")

    def test_existing_query_forms(self):
        """Reject unbalanced old conditions and retain pipe OR as an opaque old group."""
        for query in ("(subject:One", 'subject:"One', "{One)"):
            filters = [entry(label="Sample", hasTheWord=query)]
            self.assertEqual(run_plan(filters, "Sample")[1][0][2], "UNSUPPORTED_FILTER")
        filters = [entry(label="Sample", hasTheWord="subject:One | subject:Two")]
        output, decisions = run_plan(filters, "Sample")
        self.assertEqual(decisions[0][2], "ADDED")
        self.assertIn("(subject:One | subject:Two)", output[0]["properties"]["hasTheWord"])
