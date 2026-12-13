import copy
import json
from unittest import mock

from django.contrib.auth.models import User
from django.db.models import TextField
from django.db.models.functions import Cast
from django.test import SimpleTestCase, TestCase

from apps.ifc_validation_models.models import BoundedJSONField, ValidationOutcome, ValidationRequest, ValidationTask  # absolute, as in tests.py
from apps.ifc_validation_models.models import WhiteListEntry, WhiteListQueryFragment, set_user_context
from apps.ifc_validation_models.outcome_limits import CEILING_MARGIN, is_shortened, limit_outcome_value, serialised_size

ITEMS, CHARS = 50, 4000
CEILING = CHARS + CEILING_MARGIN


def instances(count, entity="IfcFaceOuterBound"):
    return [f"{entity}(#{100 + 3 * i})" for i in range(count)]


class LimitOutcomeValueTestCase(SimpleTestCase):

    def assert_limited(self, value, expected=None):
        """Limit a value and check what must hold for every result."""
        original = copy.deepcopy(value)
        limited = limit_outcome_value(value, ITEMS, CHARS)
        self.assertEqual(value, original, "the input must not be changed in place")
        self.assertLessEqual(serialised_size(limited), CEILING)
        self.assertIs(limit_outcome_value(limited, ITEMS, CHARS), limited, "limiting twice must change nothing")
        json.dumps(limited)
        if expected is not None:
            self.assertEqual(limited, expected)
        return limited

    def test_scalars_stay_unchanged(self):
        for value in (None, True, False, 0, 12345, -1.5, 10 ** 30):
            with self.subTest(value=value):
                self.assertIs(limit_outcome_value(value, ITEMS, CHARS), value)

    def test_small_values_come_back_identical(self):
        values = (
            "",
            "Nonexistent",
            "x" * CHARS,
            {"value": "Body"},
            {"entity": "IfcFace", "count": 1234},
            {"value": instances(ITEMS)},
            {"oneOf": ["IfcWall", "IfcSlab"], "context": "the type"},
            {"value": instances(ITEMS), "total": 12345},
            list(range(ITEMS)),
            ("a", "b"),
            {"num_digits": 3, "expected": [1.0, 2.0], "continuity_details": {"current_end_point": [0.0, 1.0]}},
        )
        for value in values:
            with self.subTest(value=str(value)[:40]):
                self.assertIs(limit_outcome_value(value, ITEMS, CHARS), value)

    def test_value_list_is_cut_and_gets_the_total(self):
        limited = self.assert_limited({"value": instances(12345)})
        self.assertEqual(limited, {"value": instances(ITEMS), "total": 12345})

    def test_one_of_list_is_cut_and_other_keys_are_kept(self):
        limited = self.assert_limited({"oneOf": instances(60, "IfcWall"), "context": "the type"})
        self.assertEqual(limited, {"oneOf": instances(ITEMS, "IfcWall"), "context": "the type", "total": 60})

    def test_tuples_are_cut_like_lists(self):
        limited = self.assert_limited({"value": tuple(instances(60))})
        self.assertEqual(limited, {"value": instances(ITEMS), "total": 60})
        self.assertEqual(self.assert_limited(tuple(range(60)))[-1], "… and 10 more (shortened when stored)")

    def test_existing_total_is_kept(self):
        # the gherkin layer already cut the list to 60 and recorded how many there were
        limited = self.assert_limited({"value": instances(60), "total": 100000})
        self.assertEqual(limited, {"value": instances(ITEMS), "total": 100000})

    def test_other_list_is_cut_and_ends_with_a_marker(self):
        limited = self.assert_limited(list(range(1000)))
        self.assertEqual(limited, [*range(ITEMS), "… and 950 more (shortened when stored)"])

    def test_list_under_another_key_ends_with_a_marker(self):
        limited = self.assert_limited({"candidates": instances(60)})
        self.assertEqual(limited, {"candidates": [*instances(ITEMS), "… and 10 more (shortened when stored)"]})

    def test_nested_lists_are_cut_at_every_level(self):
        limited = self.assert_limited({"value": [list(range(100)), ["a", "b"]]})
        self.assertEqual(limited, {"value": [[*range(ITEMS), "… and 50 more (shortened when stored)"], ["a", "b"]]})
        points = self.assert_limited([[float(i), 0.0, 1.0] for i in range(60)])
        self.assertEqual(len(points), ITEMS + 1)
        self.assertEqual(points[0], [0.0, 0.0, 1.0])

    def test_long_string_keeps_its_start_and_stays_a_string(self):
        message = "On instance:\n" + "#1=IfcWall('guid',$,$);" * 2000
        limited = self.assert_limited(message)
        self.assertIsInstance(limited, str)
        self.assertEqual(limited, message[:CHARS] + f"… [shortened when stored: {len(message):,} characters]")

    def test_long_string_inside_a_dict(self):
        limited = self.assert_limited({"value": "y" * 5000, "context": "name"})
        self.assertEqual(limited, {"value": "y" * CHARS + "… [shortened when stored: 5,000 characters]", "context": "name"})

    def test_unicode_is_counted_in_characters(self):
        text = "Größe in m² – 壁 " * 500
        limited = self.assert_limited(text)
        self.assertEqual(limited[:CHARS], text[:CHARS])
        self.assertTrue(limited.endswith(f"… [shortened when stored: {len(text):,} characters]"))
        self.assertEqual(self.assert_limited({"value": ["é" * 60] * 60})["value"], ["é" * 60] * ITEMS)

    def test_stricter_limits_keep_the_original_numbers(self):
        once = limit_outcome_value({"value": instances(1000)}, 100, CHARS)
        self.assertEqual(limit_outcome_value(once, ITEMS, CHARS), {"value": instances(ITEMS), "total": 1000})
        once = limit_outcome_value(list(range(1000)), 100, CHARS)
        self.assertEqual(limit_outcome_value(once, ITEMS, CHARS), [*range(ITEMS), "… and 950 more (shortened when stored)"])
        once = limit_outcome_value("z" * 9000, ITEMS, 8000)
        self.assertEqual(limit_outcome_value(once, ITEMS, CHARS), "z" * CHARS + "… [shortened when stored: 9,000 characters]")

    def test_hard_ceiling_shows_fewer_long_items(self):
        limited = self.assert_limited({"value": ["w" * 1000 for _ in range(60)]})
        self.assertEqual(limited["total"], 60)
        self.assertLess(len(limited["value"]), ITEMS)
        self.assertEqual(limited["value"][0], "w" * 1000)  # whole items are kept where they fit

    def test_hard_ceiling_shortens_items_that_do_not_fit(self):
        limited = self.assert_limited({"value": ["w" * 3000, "v" * 3000]})
        self.assertEqual(len(limited["value"]), 1)
        self.assertEqual(limited["total"], 2)
        limited = self.assert_limited({"issuer": "a" * 5000, "subject": "b" * 5000, "payload": "c" * 5000})
        self.assertEqual(set(limited), {"issuer", "subject", "payload"})
        self.assertTrue(all("shortened when stored: 5,000 characters" in text for text in limited.values()))

    def test_hard_ceiling_for_nested_lists_and_many_keys(self):
        self.assert_limited([[f"item-{i}-{j}" for j in range(60)] for i in range(60)])
        limited = self.assert_limited({f"key{i}": i for i in range(5000)})
        self.assertIsInstance(limited, str)  # last resort: the cut-off JSON text
        self.assertTrue(limited.startswith('{"key0":0,"key1":1,'))
        self.assertIn("shortened when stored", limited)

    def test_hard_ceiling_counts_json_escaping(self):
        limited = self.assert_limited('"\n' * 5000)
        self.assertTrue(limited.endswith("… [shortened when stored: 10,000 characters]"))

    def test_other_wording_for_a_view(self):
        self.assertEqual(limit_outcome_value("a" * 30, ITEMS, 10, reason="in this view"),
                         "a" * 10 + "… [shortened in this view: 30 characters]")
        self.assertEqual(limit_outcome_value([1, 2, 3], 2, CHARS, reason="in this view"),
                         [1, 2, "… and 1 more (shortened in this view)"])
        # a value that was shortened when stored is left alone, whatever the wording now
        stored = limit_outcome_value("a" * 30, ITEMS, 10)
        self.assertIs(limit_outcome_value(stored, ITEMS, 10, reason="in this view"), stored)

    def test_is_shortened_recognises_the_total_and_the_markers(self):
        for value in (None, 5, "short", "x" * CHARS, {"value": ["a"]}, {"value": ["a"], "total": 1, "other": [1]}, [1, 2]):
            with self.subTest(value=str(value)[:30]):
                self.assertEqual(is_shortened(value), isinstance(value, dict) and "total" in value)
        for value in ("x" * (CHARS + 1), {"value": instances(60)}, {"context": {"oneOf": instances(60)}},
                      instances(60), {"items": instances(60)}, {"text": "x" * (CHARS + 1)}):
            with self.subTest(value=str(value)[:30]):
                self.assertFalse(is_shortened(value))
                self.assertTrue(is_shortened(limit_outcome_value(value, ITEMS, CHARS)))
                self.assertTrue(is_shortened(limit_outcome_value(value, ITEMS, CHARS, reason="in this view")))
        # a multi-line message that was cut: its last line carries the marker
        message = limit_outcome_value("first line\n" + "x" * 5000 + "\n^", ITEMS, CHARS)
        self.assertTrue(is_shortened(message.split("\n")[-1]))
        self.assertFalse(is_shortened(message.split("\n")[0]))

class BoundedJSONFieldTestCase(TestCase):

    def setUp(self):
        user, _ = User.objects.get_or_create(id=1, defaults={"username": "SYSTEM", "is_active": True})
        set_user_context(user)
        request = ValidationRequest.objects.create(file_name="test.ifc", file="test.ifc", size=1024)
        self.task = ValidationTask.objects.create(request=request, type=ValidationTask.Type.SCHEMA)

    def outcome(self, **values):
        return ValidationOutcome(validation_task=self.task, severity=ValidationOutcome.OutcomeSeverity.ERROR, **values)

    def test_the_two_outcome_fields_are_bounded(self):
        for name in ("expected", "observed"):
            self.assertIsInstance(ValidationOutcome._meta.get_field(name), BoundedJSONField)

    def test_save_and_create_store_a_limited_value(self):
        message = "m" * 50000
        saved = self.outcome(observed=message)
        saved.save()
        created = ValidationOutcome.objects.create(
            validation_task=self.task, severity=ValidationOutcome.OutcomeSeverity.ERROR,
            observed={"value": instances(12345)}, expected={"oneOf": instances(60, "IfcWall")})
        self.assertEqual(ValidationOutcome.objects.get(pk=saved.pk).observed,
                         "m" * CHARS + "… [shortened when stored: 50,000 characters]")
        stored = ValidationOutcome.objects.get(pk=created.pk)
        self.assertEqual(stored.observed, {"value": instances(ITEMS), "total": 12345})
        self.assertEqual(stored.expected, {"oneOf": instances(ITEMS, "IfcWall"), "total": 60})

    def test_bulk_create_stores_limited_values(self):
        ValidationOutcome.objects.bulk_create(
            [self.outcome(observed=f"{i}:" + "s" * 50000) for i in range(3)] + [self.outcome(observed="short")], batch_size=2)
        stored = list(ValidationOutcome.objects.order_by("id").values_list("observed", flat=True))
        self.assertEqual(len(stored), 4)
        self.assertEqual(stored[3], "short")
        for i, text in enumerate(stored[:3]):
            self.assertTrue(text.startswith(f"{i}:sss"))
            self.assertEqual(len(text), CHARS + len("… [shortened when stored: 50,002 characters]"))

    def test_update_stores_a_limited_value(self):
        outcome = self.outcome(observed="short")
        outcome.save()
        ValidationOutcome.objects.filter(pk=outcome.pk).update(observed=list(range(100)))
        self.assertEqual(ValidationOutcome.objects.get(pk=outcome.pk).observed,
                         [*range(ITEMS), "… and 50 more (shortened when stored)"])

    def test_small_values_and_null_are_stored_as_they_are(self):
        values = (None, "Nonexistent", 3, 2.5, True, {"entity": "IfcFace", "count": 1234}, {"value": ["a", "b"]}, [1, 2, 3])
        ValidationOutcome.objects.bulk_create([self.outcome(observed=value, expected=value) for value in values])
        stored = list(ValidationOutcome.objects.order_by("id").values_list("observed", "expected"))
        self.assertEqual(stored, [(value, value) for value in values])

    def test_lookups_with_short_right_hand_sides_are_unchanged(self):
        ValidationOutcome.objects.bulk_create([
            self.outcome(observed="Nonexistent"),
            self.outcome(observed={"value": "Body"}),
            self.outcome(observed={"entity": "IfcFace", "count": 1234}),
        ])
        outcomes = ValidationOutcome.objects
        self.assertEqual(outcomes.filter(observed="Nonexistent").count(), 1)
        self.assertEqual(outcomes.filter(observed={"value": "Body"}).count(), 1)
        self.assertEqual(outcomes.filter(observed__value="Body").count(), 1)
        self.assertEqual(outcomes.filter(observed__entity="IfcFace", observed__count=1234).count(), 1)
        self.assertEqual(outcomes.filter(observed__count__gt=1000).count(), 1)
        self.assertEqual(outcomes.filter(observed__isnull=False).count(), 3)
        as_text = outcomes.annotate(text=Cast("observed", TextField()))
        self.assertEqual(as_text.filter(text__icontains="ifcface").count(), 1)

    def test_allowlist_fragment_matches_the_stored_start_of_a_long_value(self):
        # explicit ids: a database built from the migrations already holds the seeded entries
        entry = WhiteListEntry.objects.create(id=9001, description="known exception", created_by=User.objects.get(id=1))
        WhiteListQueryFragment.objects.create(id=9001, whitelist_entry=entry, column="observed", operation="CONTAINS",
                                              right_hand_side="=IfcTransformerType(")
        early = self.outcome(observed="On instance:\n#7=IfcTransformerType('guid');" + "x" * 50000)
        late = self.outcome(observed="x" * 50000 + "#7=IfcTransformerType('guid');")
        ValidationOutcome.objects.bulk_create([early, late])
        severities = dict(ValidationOutcome.objects.with_effective_severity().values_list("observed", "effective_severity"))
        self.assertEqual(sorted(severities.values()),
                         [ValidationOutcome.OutcomeSeverity.PASSED, ValidationOutcome.OutcomeSeverity.ERROR])
        passed = next(text for text, severity in severities.items() if severity == ValidationOutcome.OutcomeSeverity.PASSED)
        self.assertTrue(passed.startswith("On instance:"))

    def test_limits_come_from_the_settings(self):
        with mock.patch("apps.ifc_validation_models.settings.OUTCOME_MAX_LIST_ITEMS", 2), \
                mock.patch("apps.ifc_validation_models.settings.OUTCOME_MAX_FIELD_CHARS", 10):
            outcome = self.outcome(observed={"value": ["a", "b", "c"]}, expected="e" * 30)
            outcome.save()
        stored = ValidationOutcome.objects.get(pk=outcome.pk)
        self.assertEqual(stored.observed, {"value": ["a", "b"], "total": 3})
        self.assertEqual(stored.expected, "e" * 10 + "… [shortened when stored: 30 characters]")

    def test_shortening_is_logged(self):
        with self.assertLogs("apps.ifc_validation_models.models", level="INFO") as logs:
            ValidationOutcome.objects.bulk_create([
                self.outcome(observed="short"),
                self.outcome(observed={"value": instances(12345)}),
                self.outcome(observed="m" * 50000),
            ])
        self.assertEqual(logs.output, ["INFO:apps.ifc_validation_models.models:Outcome value shortened when stored: field=observed"] * 2)
