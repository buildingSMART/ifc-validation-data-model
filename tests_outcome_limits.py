import copy
import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from apps.ifc_validation_models.models import BoundedJSONField, ValidationOutcome, ValidationRequest, ValidationTask  # absolute, as in tests.py
from apps.ifc_validation_models.models import WhiteListEntry, WhiteListQueryFragment, set_user_context
from apps.ifc_validation_models.outcome_limits import CEILING_MARGIN, is_shortened, limit_outcome_value

ITEMS, CHARS = 50, 4000


def instances(count, entity="IfcFace"):
    return [f"{entity}(#{i})" for i in range(count)]


def cut(text, reason="when stored"):
    marker = f"… [shortened {reason}: {len(text):,} characters]"
    return text[:CHARS - len(marker)] + marker


class LimitOutcomeValueTestCase(SimpleTestCase):

    def limited(self, value):
        original = copy.deepcopy(value)
        limited = limit_outcome_value(value, ITEMS, CHARS)
        self.assertEqual(value, original, "the input must not change")
        size = len(limited) if isinstance(limited, str) else len(json.dumps(limited, ensure_ascii=False))
        self.assertLessEqual(size, CHARS + CEILING_MARGIN)
        self.assertIs(limit_outcome_value(limited, ITEMS, CHARS), limited, "limiting twice must change nothing")
        return limited

    def test_small_values_come_back_as_they_are(self):
        for value in (None, True, 12345, -1.5, "", "x" * CHARS, {"entity": "IfcFace", "count": 1234},
                      {"value": instances(ITEMS), "total": 12345}, list(range(ITEMS)), ("a", "b")):
            with self.subTest(value=str(value)[:40]):
                self.assertIs(limit_outcome_value(value, ITEMS, CHARS), value)

    def test_value_and_one_of_lists_keep_the_first_items_and_get_a_total(self):
        self.assertEqual(self.limited({"value": instances(12345)}), {"value": instances(ITEMS), "total": 12345})
        self.assertEqual(self.limited({"oneOf": tuple(instances(60)), "context": "the type"}),
                         {"oneOf": instances(ITEMS), "context": "the type", "total": 60})
        # the gherkin rules cut the list already and know the real number
        self.assertEqual(self.limited({"value": instances(60), "total": 100000}), {"value": instances(ITEMS), "total": 100000})

    def test_other_lists_end_with_a_marker(self):
        self.assertEqual(self.limited(list(range(1000))), [*range(ITEMS - 1), "… and 951 more (shortened when stored)"])
        self.assertEqual(self.limited({"candidates": [list(range(60)), ["a"]]}),
                         {"candidates": [[*range(ITEMS - 1), "… and 11 more (shortened when stored)"], ["a"]]})

    def test_long_text_keeps_its_start(self):
        message = "On instance:\n" + "#1=IfcWall('guid',$,$);" * 2000
        self.assertEqual(self.limited(message), cut(message))
        self.assertEqual(self.limited({"value": "é" * 5000, "context": "name"}), {"value": cut("é" * 5000), "context": "name"})

    def test_hard_ceiling_keeps_the_start_of_the_json_text(self):
        for value in ({"value": ["w" * 1000] * 60}, {f"key{i}": i for i in range(5000)}, '"\n' * 5000):
            with self.subTest(value=str(value)[:30]):
                limited = self.limited(value)
                self.assertIsInstance(limited, str)
                self.assertTrue(is_shortened(limited))

    def test_wording_for_a_view(self):
        self.assertEqual(limit_outcome_value("a" * 5000, ITEMS, CHARS, reason="in this view"), cut("a" * 5000, "in this view"))
        stored = limit_outcome_value("a" * 5000, ITEMS, CHARS)
        self.assertIs(limit_outcome_value(stored, ITEMS, CHARS, reason="in this view"), stored)

    def test_is_shortened(self):
        self.assertTrue(is_shortened(cut("x" * 5000)))
        self.assertTrue(is_shortened(cut("x" * 5000, "in this view")))
        for value in ("x" * 5000, "short", None, {"value": ["a"], "total": 3}):
            self.assertFalse(is_shortened(value))


class BoundedJSONFieldTestCase(TestCase):

    def setUp(self):
        user, _ = User.objects.get_or_create(id=1, defaults={"username": "SYSTEM", "is_active": True})
        set_user_context(user)
        request = ValidationRequest.objects.create(file_name="test.ifc", file="test.ifc", size=1024)
        self.task = ValidationTask.objects.create(request=request, type=ValidationTask.Type.SCHEMA)

    def outcome(self, **values):
        return ValidationOutcome(validation_task=self.task, severity=ValidationOutcome.OutcomeSeverity.ERROR, **values)

    def stored(self):
        return list(ValidationOutcome.objects.order_by("id").values_list("observed", flat=True))

    def test_the_two_outcome_fields_are_bounded(self):
        for name in ("expected", "observed"):
            self.assertIsInstance(ValidationOutcome._meta.get_field(name), BoundedJSONField)

    def test_every_way_of_writing_stores_a_limited_value(self):
        self.outcome(observed="m" * 50000).save()
        ValidationOutcome.objects.create(validation_task=self.task, severity=ValidationOutcome.OutcomeSeverity.ERROR,
                                         observed={"value": instances(12345)})
        ValidationOutcome.objects.bulk_create([self.outcome(observed="b" * 50000), self.outcome(observed="short")])
        ValidationOutcome.objects.filter(observed="short").update(observed=list(range(100)))
        self.assertEqual(self.stored(), [cut("m" * 50000), {"value": instances(ITEMS), "total": 12345}, cut("b" * 50000),
                                         [*range(ITEMS - 1), "… and 51 more (shortened when stored)"]])

    def test_small_values_and_lookups_are_unchanged(self):
        values = [None, "Nonexistent", 3, True, {"entity": "IfcFace", "count": 1234}, {"value": "Body"}, [1, 2]]
        ValidationOutcome.objects.bulk_create([self.outcome(observed=value) for value in values])
        self.assertEqual(self.stored(), values)
        outcomes = ValidationOutcome.objects
        self.assertEqual(outcomes.filter(observed="Nonexistent").count(), 1)
        self.assertEqual(outcomes.filter(observed__value="Body").count(), 1)
        self.assertEqual(outcomes.filter(observed__entity="IfcFace", observed__count__gt=1000).count(), 1)

    def test_allowlist_fragment_matches_the_start_of_a_long_value(self):
        # explicit ids: a database built from the migrations already holds the seeded entries
        entry = WhiteListEntry.objects.create(id=9001, description="known exception", created_by=User.objects.get(id=1))
        WhiteListQueryFragment.objects.create(id=9001, whitelist_entry=entry, column="observed", operation="CONTAINS",
                                              right_hand_side="=IfcTransformerType(")
        ValidationOutcome.objects.bulk_create([
            self.outcome(observed="On instance:\n#7=IfcTransformerType('guid');" + "x" * 50000),
            self.outcome(observed="x" * 50000 + "#7=IfcTransformerType('guid');"),
        ])
        severities = ValidationOutcome.objects.with_effective_severity().order_by("id").values_list("effective_severity", flat=True)
        self.assertEqual(list(severities), [ValidationOutcome.OutcomeSeverity.PASSED, ValidationOutcome.OutcomeSeverity.ERROR])

    def test_limits_come_from_the_settings_and_shortening_is_logged(self):
        with mock.patch("apps.ifc_validation_models.settings.OUTCOME_MAX_LIST_ITEMS", 2), \
                self.assertLogs("apps.ifc_validation_models.models", level="INFO") as logs:
            self.outcome(observed={"value": ["a", "b", "c"]}, expected="short").save()
        self.assertEqual(ValidationOutcome.objects.get().observed, {"value": ["a", "b"], "total": 3})
        self.assertEqual(logs.output, ["INFO:apps.ifc_validation_models.models:Outcome value shortened when stored: field=observed"])
