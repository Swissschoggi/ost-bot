import gzip
import json
import random
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import ost_data


def sample_modules():
    return [
        {
            "id": "INT",
            "name": "Intro",
            "url": "allModules/1_M_INT.json",
            "ects": 5,
            "term": "HS",
            "isMandatory": True,
            "isDeactivated": False,
            "recommendedModuleIds": [],
            "dependentModuleIds": [],
            "successorModuleId": "ADV",
            "predecessorModuleId": None,
            "categoriesForColoring": ["Inf"],
        },
        {
            "id": "ADV",
            "name": "Advanced",
            "url": "allModules/2_M_ADV.json",
            "ects": 5,
            "term": "FS",
            "isMandatory": False,
            "isDeactivated": False,
            "recommendedModuleIds": [],
            "dependentModuleIds": ["INT"],
            "successorModuleId": "DEEP",
            "predecessorModuleId": "INT",
            "categoriesForColoring": ["Inf"],
        },
        {
            "id": "DEEP",
            "name": "Deep Dive",
            "url": "allModules/3_M_DEEP.json",
            "ects": 5,
            "term": "FS",
            "isMandatory": False,
            "isDeactivated": False,
            "recommendedModuleIds": [],
            "dependentModuleIds": [],
            "successorModuleId": None,
            "predecessorModuleId": "ADV",
            "categoriesForColoring": ["Inf"],
        },
        {
            "id": "ELEC",
            "name": "Elective",
            "url": "allModules/4_M_ELEC.json",
            "ects": 4,
            "term": "HS",
            "isMandatory": False,
            "isDeactivated": False,
            "recommendedModuleIds": [],
            "dependentModuleIds": [],
            "successorModuleId": None,
            "predecessorModuleId": None,
            "categoriesForColoring": ["Inf"],
        },
        {
            "id": "OLD",
            "name": "Old Module",
            "url": "allModules/5_M_OLD.json",
            "ects": 5,
            "term": "HS",
            "isMandatory": False,
            "isDeactivated": True,
            "recommendedModuleIds": [],
            "dependentModuleIds": [],
            "successorModuleId": None,
            "predecessorModuleId": None,
            "categoriesForColoring": ["Inf"],
        },
        {
            "id": "OTH",
            "name": "Other Studies",
            "url": "allModules/6_M_OTH.json",
            "ects": 3,
            "term": "both",
            "isMandatory": False,
            "isDeactivated": False,
            "recommendedModuleIds": [],
            "dependentModuleIds": [],
            "successorModuleId": None,
            "predecessorModuleId": None,
            "categoriesForColoring": ["GWR"],
        },
    ]


def sample_categories():
    return [
        {
            "id": "Inf",
            "name": "Informatik",
            "required_ects": 14,
            "modules": [
                {"id": "INT", "name": "Intro", "url": "allModules/1_M_INT.json"},
                {"id": "ADV", "name": "Advanced", "url": "allModules/2_M_ADV.json"},
                {"id": "DEEP", "name": "Deep Dive", "url": "allModules/3_M_DEEP.json"},
                {"id": "ELEC", "name": "Elective", "url": "allModules/4_M_ELEC.json"},
                {"id": "OLD", "name": "Old Module", "url": "allModules/5_M_OLD.json"},
            ],
        },
        {
            "id": "GWR",
            "name": "Gesellschaft, Wirtschaft und Recht",
            "required_ects": 3,
            "modules": [{"id": "OTH", "name": "Other Studies", "url": "allModules/6_M_OTH.json"}],
        },
    ]


def sample_focuses():
    return [
        {
            "id": "SE",
            "name": "Software Engineering",
            "url": "focuses/SE.json",
            "modules": [
                {"id": "INT", "name": "Intro", "url": "allModules/1_M_INT.json"},
                {"id": "ADV", "name": "Advanced", "url": "allModules/2_M_ADV.json"},
                {"id": "DEEP", "name": "Deep Dive", "url": "allModules/3_M_DEEP.json"},
            ],
        }
    ]


def build_sample_root():
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    ost_data.save_json(root / "data" / "modules.json.gz", sample_modules())
    ost_data.save_json(root / "data21" / "categories.json.gz", sample_categories())
    ost_data.save_json(root / "data21" / "focuses.json.gz", sample_focuses())
    return root, temp


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.root, self._temp = build_sample_root()
        self.repo = ost_data.load_repository(self.root, "21")

    def tearDown(self):
        self._temp.cleanup()

    def test_loads_compressed_data(self):
        self.assertEqual(len(self.repo.modules), 6)
        self.assertEqual(len(self.repo.categories), 2)
        self.assertEqual(len(self.repo.focuses), 1)
        self.assertEqual(self.repo.study_order, "21")
        self.assertEqual(self.repo.get_module("adv")["name"], "Advanced")

    def test_falls_back_to_plain_json(self):
        plain_root = Path(self._temp.name) / "plain"
        data_dir = plain_root / "data"
        study_dir = plain_root / "data21"
        data_dir.mkdir(parents=True)
        study_dir.mkdir(parents=True)
        with open(data_dir / "modules.json", "w", encoding="utf-8") as handle:
            json.dump(sample_modules(), handle)
        with open(study_dir / "categories.json", "w", encoding="utf-8") as handle:
            json.dump(sample_categories(), handle)
        with open(study_dir / "focuses.json", "w", encoding="utf-8") as handle:
            json.dump(sample_focuses(), handle)
        repo = ost_data.load_repository(plain_root, "21")
        self.assertEqual(len(repo.modules), 6)

    def test_search_ranking_and_fields(self):
        exact = ost_data.search_modules(self.repo, "adv")
        self.assertEqual(exact[0]["id"], "ADV")

        by_category = ost_data.search_modules(self.repo, "informatik")
        self.assertTrue(by_category)
        self.assertTrue(all(module["id"] != "OTH" for module in by_category))

        by_focus = ost_data.search_modules(self.repo, "software engineering")
        self.assertEqual({module["id"] for module in by_focus}, {"INT", "ADV", "DEEP"})

        multi_token = ost_data.search_modules(self.repo, "deep dive")
        self.assertEqual(multi_token[0]["id"], "DEEP")

    def test_search_deactivated_is_ranked_lower(self):
        results = ost_data.search_modules(self.repo, "old")
        self.assertEqual(results[0]["id"], "OLD")
        self.assertTrue(results[0]["isDeactivated"])

    def test_autocomplete_empty_lists_mandatory_first_and_skips_deactivated(self):
        result = ost_data.autocomplete_modules(self.repo, "")
        self.assertEqual(result[0]["id"], "INT")
        self.assertNotIn("OLD", [module["id"] for module in result])

    def test_category_and_focus_stats_exclude_deactivated(self):
        category = self.repo.get_category("Inf")
        total, active, all_modules = ost_data.category_stats(self.repo, category)
        self.assertEqual(total, 19)
        self.assertEqual(len(active), 4)
        self.assertEqual(len(all_modules), 5)

        focus = self.repo.get_focus("SE")
        focus_total, focus_active, _ = ost_data.focus_stats(self.repo, focus)
        self.assertEqual(focus_total, 15)
        self.assertEqual(len(focus_active), 3)

    def test_module_chains(self):
        predecessors = ost_data.module_chain(self.repo, "DEEP", "predecessorModuleId")
        self.assertEqual([module["id"] for module in predecessors], ["INT", "ADV", "DEEP"])
        successors = ost_data.module_chain(self.repo, "INT", "successorModuleId")
        self.assertEqual([module["id"] for module in successors], ["INT", "ADV", "DEEP"])

    def test_semester_plan_respects_dependencies_and_terms(self):
        plan = ost_data.build_semester_plan(
            self.repo,
            start_term="HS",
            semester_count=4,
            focus="SE",
            ects_per_semester=20,
        )
        semesters = plan["semesters"]
        first_ids = [module["id"] for module in semesters[0]["modules"]]
        second_ids = [module["id"] for module in semesters[1]["modules"]]
        fourth_ids = [module["id"] for module in semesters[3]["modules"]]
        self.assertEqual(first_ids, ["INT"])
        self.assertEqual(second_ids, ["ADV"])
        self.assertEqual(fourth_ids, ["DEEP"])
        self.assertEqual(plan["leftover"], [])

    def test_semester_plan_respects_ects_cap_and_excludes_deactivated(self):
        plan = ost_data.build_semester_plan(
            self.repo,
            start_term="HS",
            semester_count=6,
            ects_per_semester=6,
        )
        all_planned = set()
        for semester in plan["semesters"]:
            self.assertLessEqual(semester["ects"], 6)
            for module in semester["modules"]:
                all_planned.add(module["id"])
        self.assertNotIn("OLD", all_planned)
        self.assertIn("OTH", all_planned)

    def test_semester_plan_validation(self):
        with self.assertRaises(ValueError):
            ost_data.build_semester_plan(self.repo, start_term="XX")
        with self.assertRaises(ValueError):
            ost_data.build_semester_plan(self.repo, focus="Missing")


class QuoteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.root = Path(temp.name)
        self._temp = temp

    def tearDown(self):
        self._temp.cleanup()

    def test_add_list_random_persist(self):
        entry = ost_data.add_quote("Hello", "Prof X", "Math", "2026-01-01", author_id=42, root=self.root)
        self.assertEqual(entry["professor"], "Prof X")
        self.assertEqual(entry["course"], "Math")
        path = ost_data.quotes_path(self.root)
        self.assertTrue(path.exists())
        self.assertTrue(path.name.endswith(".gz"))
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(len(stored), 1)

        ost_data.add_quote("Second", "Prof Y", root=self.root)
        quotes = ost_data.load_quotes(self.root)
        self.assertEqual(len(quotes), 2)
        self.assertIsNone(quotes[1]["course"])

        chosen = ost_data.random_quote(quotes, rng=random.Random(1))
        self.assertIn(chosen["quote"], {"Hello", "Second"})
        self.assertIsNone(ost_data.random_quote([]))

    def test_add_quote_validation(self):
        with self.assertRaises(ValueError):
            ost_data.add_quote("  ", "Prof", root=self.root)
        with self.assertRaises(ValueError):
            ost_data.add_quote("Text", " ", root=self.root)


class ReminderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.root = Path(temp.name)
        self._temp = temp

    def tearDown(self):
        self._temp.cleanup()

    def test_parse_datetime_input(self):
        with_time = ost_data.parse_datetime_input("2026-01-15 17:00", "Europe/Zurich")
        self.assertEqual(with_time, datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc))
        date_only = ost_data.parse_datetime_input("15.01.2026", "Europe/Zurich")
        self.assertEqual(date_only, datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            ost_data.parse_datetime_input("not a date", "Europe/Zurich")

    def test_format_datetime_local(self):
        formatted = ost_data.format_datetime_local("2026-01-15T16:00:00+00:00", "Europe/Zurich")
        self.assertEqual(formatted, "15.01.2026 17:00")

    def test_add_list_split_delete(self):
        due = datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc)
        first = ost_data.add_reminder(10, 20, "Test", due, guild_id=30, root=self.root)
        second = ost_data.add_reminder(11, 20, "Other", due, root=self.root)
        self.assertEqual(first["id"], 1)
        self.assertEqual(second["id"], 2)

        mine = ost_data.list_reminders_for_user(10, root=self.root)
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["text"], "Test")

        reminders = ost_data.load_reminders(self.root)
        past, remaining = ost_data.split_due_reminders(reminders, datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(len(past), 0)
        self.assertEqual(len(remaining), 2)

        past, remaining = ost_data.split_due_reminders(reminders, datetime(2026, 2, 1, tzinfo=timezone.utc))
        self.assertEqual(len(past), 2)
        self.assertEqual(len(remaining), 0)

        self.assertFalse(ost_data.delete_reminder(1, user_id=99, root=self.root))
        self.assertTrue(ost_data.delete_reminder(1, user_id=10, root=self.root))
        self.assertEqual(len(ost_data.load_reminders(self.root)), 1)


class StorageTests(unittest.TestCase):
    def test_save_json_uses_compact_gzip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data = [{"id": "A", "name": "Test Module", "url": "allModules/a.json"}] * 20
            path = root / "data.json.gz"
            ost_data.save_json(path, data)
            plain = root / "data.json"
            ost_data.save_json(plain, data)
            self.assertLess(path.stat().st_size, plain.stat().st_size)
            self.assertNotIn(b'": ', gzip.decompress(path.read_bytes())[:200])


if __name__ == "__main__":
    unittest.main()
