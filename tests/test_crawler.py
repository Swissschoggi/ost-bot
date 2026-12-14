import tempfile
import unittest
from pathlib import Path

import crawler
import ost_data


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers or {}, "timeout": timeout})
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class ApiClientTests(unittest.TestCase):
    def test_conditional_get_and_cache_persistence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "cache.json.gz"
            session = FakeSession(
                [
                    FakeResponse(200, {"value": 1}, {"ETag": '"abc"', "Last-Modified": "Mon"}),
                    FakeResponse(304),
                ]
            )
            client = crawler.ApiClient(
                base_url="https://example.test/",
                cache_path=cache_path,
                session=session,
            )
            first = client.get_json("allModules/a.json")
            self.assertEqual(first, {"value": 1})
            client.save()

            reloaded = crawler.ApiClient(
                base_url="https://example.test/",
                cache_path=cache_path,
                session=session,
            )
            second = reloaded.get_json("allModules/a.json")
            self.assertEqual(second, {"value": 1})
            self.assertEqual(session.calls[1]["headers"]["If-None-Match"], '"abc"')
            self.assertEqual(session.calls[1]["headers"]["If-Modified-Since"], "Mon")
            self.assertEqual(len(session.calls), 2)
            reloaded.save(prune=True)

            stored = ost_data.load_json(cache_path)
            self.assertIn("allModules/a.json", stored["responses"])

    def test_prune_removes_unseen_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "cache.json.gz"
            ost_data.save_json(
                cache_path,
                {
                    "responses": {
                        "old": {"etag": '"old"', "body": {"value": "old"}},
                    }
                },
            )
            session = FakeSession([FakeResponse(200, {"value": "new"}, {"ETag": '"new"'})])
            client = crawler.ApiClient(cache_path=cache_path, session=session)
            client.get_json("new")
            client.save(prune=True)
            stored = ost_data.load_json(cache_path)
            self.assertEqual(list(stored["responses"]), ["new"])

    def test_retries_without_conditional_headers_when_304_has_no_body(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "cache.json.gz"
            ost_data.save_json(cache_path, {"responses": {"page": {"etag": '"x"'}}})
            session = FakeSession([FakeResponse(304), FakeResponse(200, {"ok": True})])
            client = crawler.ApiClient(cache_path=cache_path, session=session)
            result = client.get_json("page")
            self.assertEqual(result, {"ok": True})
            self.assertEqual(session.calls[1]["headers"], {})


class OverwriteDataTests(unittest.TestCase):
    def test_duplicate_override_entries_are_merged(self):
        module = {"id": "RheKI", "successorModuleId": None, "predecessorModuleId": None, "isMandatory": True}
        crawler.overwrite_module_with_data(module)
        self.assertEqual(module["successorModuleId"], "RheKoI")
        self.assertEqual(module["predecessorModuleId"], "RKI")
        self.assertFalse(module["isMandatory"])


def sample_api_mapping():
    study_template = {
        "kredits": [
            {
                "kategorien": [{"kuerzel": "Kat_Inf", "bezeichnung": "Informatik"}],
                "minKredits": 10,
            }
        ],
        "zuordnungen": [
            {
                "kuerzel": "M_A",
                "bezeichnung": "Module A",
                "url": "allModules/a.json",
                "kategorien": [{"kuerzel": "Kat_Inf", "bezeichnung": "Informatik", "kreditpunkte": 5}],
            }
        ],
        "spezialisierungen": [
            {"kuerzel": "F1", "bezeichnung": "Focus 1", "url": "focuses/f1.json"}
        ],
    }
    module_a = {
        "kuerzel": "M_A",
        "bezeichnung": "Module A",
        "url": "allModules/a.json",
        "kreditpunkte": 5,
        "zustand": "aktiv",
        "durchfuehrungen": {"beginSemester": "HS", "endSemester": "HS"},
        "nachfolger": {"kuerzel": "M_B"},
    }
    module_b = {
        "kuerzel": "M_B",
        "bezeichnung": "Module B",
        "url": "allModules/b.json",
        "kreditpunkte": 4,
        "zustand": "aktiv",
        "durchfuehrungen": {"beginSemester": "FS", "endSemester": "FS"},
    }
    study_with_b = {
        **study_template,
        "zuordnungen": [
            *study_template["zuordnungen"],
            {
                "kuerzel": "M_B",
                "bezeichnung": "Module B",
                "url": "allModules/b.json",
                "kategorien": [{"kuerzel": "Kat_Inf", "bezeichnung": "Informatik", "kreditpunkte": 4}],
            },
        ],
    }
    extra = {
        "kuerzel": "M_MGE",
        "bezeichnung": "Extra Module",
        "kreditpunkte": 2,
        "zuordnungen": [
            {
                "url": "allStudies/10246_I.json",
                "kategorien": [{"kuerzel": "Kat_Inf", "bezeichnung": "Informatik", "kreditpunkte": 2}],
            },
            {
                "url": "allStudies/10191_I.json",
                "kategorien": [{"kuerzel": "Kat_Inf", "bezeichnung": "Informatik", "kreditpunkte": 2}],
            },
        ],
    }
    return {
        "allStudies/10246_I.json": study_with_b,
        "allStudies/10191_I.json": study_with_b,
        "allModules/a.json": module_a,
        "allModules/b.json": module_b,
        "allModules/28254_M_MGE.json": extra,
        "allModules/44037_M_IKBH.json": {
            **extra,
            "kuerzel": "M_IKBH",
            "bezeichnung": "IKBH",
        },
        "allModules/55066_M_IKBD.json": {
            **extra,
            "kuerzel": "M_IKBD",
            "bezeichnung": "IKBD",
        },
        "focuses/f1.json": {"zuordnungen": [{"kuerzel": "M_A"}, {"kuerzel": "M_B"}]},
    }


class MappingSession:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers or {}, "timeout": timeout})
        key = url.replace("https://studien.ost.ch/", "")
        if headers and headers.get("If-None-Match"):
            return FakeResponse(304)
        return FakeResponse(200, self.mapping[key], {"ETag": f'"{key}"'})

    def close(self):
        pass


class RefreshAllTests(unittest.TestCase):
    def test_refresh_all_writes_compressed_outputs_and_uses_conditional_requests(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mapping = sample_api_mapping()
            session = MappingSession(mapping)
            result = crawler.refresh_all(root, session=session)
            self.assertEqual(result["module_count"], 5)

            modules = ost_data.load_json(root / "data" / "modules.json.gz")
            categories = ost_data.load_json(root / "data21" / "categories.json.gz")
            focuses = ost_data.load_json(root / "data21" / "focuses.json.gz")
            self.assertEqual(len(modules), 5)
            self.assertTrue(categories)
            self.assertEqual(focuses[0]["modules"][0]["id"], "A")
            self.assertTrue((root / "data23" / "categories.json.gz").exists())
            self.assertFalse((root / "data" / "modules.json").exists())
            self.assertTrue((root / "data" / ".api_cache.json.gz").exists())

            module_a = next(module for module in modules if module["id"] == "A")
            module_b = next(module for module in modules if module["id"] == "B")
            self.assertEqual(module_a["successorModuleId"], "B")
            self.assertEqual(module_b["predecessorModuleId"], "A")

            second_session = MappingSession(mapping)
            crawler.refresh_all(root, session=second_session)
            self.assertTrue(second_session.calls)
            self.assertTrue(all(call["headers"].get("If-None-Match") for call in second_session.calls))


if __name__ == "__main__":
    unittest.main()
