from __future__ import annotations

import argparse
import datetime
import logging
import sys
from pathlib import Path

import requests

from ost_data import BASE_DIR, load_json, save_json

BASE_URL = "https://studien.ost.ch/"
logger = logging.getLogger(__name__)

overwrite_module_data = {
    "ExEv": [["term", "HS"]],
    "ComEng1": [["term", "FS"]],
    "ComEng2": [["term", "HS"]],
    "SEProj": [["term", "FS"], ["isMandatory", True]],
    "PF": [["isDeactivated", True]],
    "SE1": [["successorModuleId", "SEP2"]],
    "SE2": [["successorModuleId", "SEP2"]],
    "SEP1": [["predecessorModuleId", "SE1"], ["isMandatory", True]],
    "SEP2": [["predecessorModuleId", "SE2"], ["isMandatory", True]],
    "BuPro": [["successorModuleId", "WI2"]],
    "WI2": [["predecessorModuleId", "BuPro"]],
    "RheKI": [["successorModuleId", "RheKoI"], ["predecessorModuleId", "RKI"]],
    "RheKoI": [["predecessorModuleId", "RheKI"]],
    "RKI": [["successorModuleId", "RheKI"]],
    "SDW": [["successorModuleId", "IBN"]],
    "IBN": [["predecessorModuleId", "SDW"]],
    "FunProg": [["successorModuleId", "FP"]],
    "FP": [["predecessorModuleId", "FunProg"]],
    "WIoT": [["successorModuleId", "WsoT"]],
    "WsoT": [["predecessorModuleId", "WIoT"]],
    "SecSW": [["successorModuleId", "SecSoW"]],
    "SecSoW": [["predecessorModuleId", "SecSW"]],
    "Inno2": [["successorModuleId", "Inno_2"]],
    "Inno_2": [["predecessorModuleId", "Inno2"]],
    "BAI21": [["term", "both"], ["isMandatory", True]],
    "SAI21": [["term", "both"], ["isMandatory", True]],
    "IKBH": [["successorModuleId", "IKBD"]],
    "IKBD": [["predecessorModuleId", "IKBH"]],
}


class ApiClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        *,
        cache_path: str | Path | None = None,
        timeout: float = 15,
        session: requests.Session | None = None,
        use_cache: bool = True,
    ):
        self.base_url = base_url
        self.cache_path = Path(cache_path) if cache_path else None
        self.timeout = timeout
        self.session = session or requests.Session()
        self.use_cache = use_cache
        self.cache: dict = {"responses": {}}
        self._dirty = False
        self._seen: set[str] = set()
        if use_cache and self.cache_path and self.cache_path.exists():
            try:
                loaded = load_json(self.cache_path)
                if isinstance(loaded, dict) and isinstance(loaded.get("responses"), dict):
                    self.cache = loaded
            except (OSError, ValueError):
                logger.warning("Ignoring invalid API cache at %s", self.cache_path)

    def _full_url(self, url: str) -> str:
        if url.startswith("http://") or url.startswith("https://"):
            return url
        return f"{self.base_url}{url.lstrip('/')}"

    def get_json(self, url: str):
        full_url = self._full_url(url)
        responses = self.cache.setdefault("responses", {})
        entry = responses.get(url) if self.use_cache else None
        headers: dict[str, str] = {}
        if isinstance(entry, dict):
            if entry.get("etag"):
                headers["If-None-Match"] = entry["etag"]
            if entry.get("last_modified"):
                headers["If-Modified-Since"] = entry["last_modified"]

        response = self.session.get(full_url, headers=headers, timeout=self.timeout)
        if response.status_code == 304:
            if isinstance(entry, dict) and "body" in entry:
                self._seen.add(url)
                return entry["body"]
            response = self.session.get(full_url, timeout=self.timeout)
        response.raise_for_status()
        data = response.json()

        if self.use_cache:
            cached: dict = {"body": data}
            etag = response.headers.get("ETag")
            if etag:
                cached["etag"] = etag
            last_modified = response.headers.get("Last-Modified")
            if last_modified:
                cached["last_modified"] = last_modified
            responses[url] = cached
            self._dirty = True
        self._seen.add(url)
        return data

    def save(self, *, prune: bool = False) -> None:
        if not self.use_cache or not self.cache_path:
            return
        if prune:
            responses = self.cache.get("responses", {})
            pruned = {url: value for url, value in responses.items() if url in self._seen}
            if pruned != responses:
                self.cache["responses"] = pruned
                self._dirty = True
        if self._dirty:
            save_json(self.cache_path, self.cache)
            self._dirty = False

    def close(self) -> None:
        self.session.close()


def getIdForModule(kuerzel: str) -> str:
    return kuerzel.removeprefix("M_").replace("_p", "p")


def getIdForCategory(kuerzel: str) -> str:
    return kuerzel.removeprefix("I-").removeprefix("I_").removeprefix("Kat_").replace("IKTS-help", "GWRIKTS")


def create_module(content: dict) -> dict:
    return {
        "id": getIdForModule(content["kuerzel"]),
        "name": content["bezeichnung"].strip(),
        "url": content["url"],
        "focuses": [],
        "categories": set(),
        "ects": 0,
        "isDeactivated": False,
        "term": "",
        "recommendedModuleIds": set(),
        "dependentModuleIds": set(),
        "successorModuleId": None,
        "predecessorModuleId": None,
    }


def set_term_for_module(module: dict, moduleContent: dict) -> None:
    if "durchfuehrungen" in moduleContent:
        if "endSemester" in moduleContent["durchfuehrungen"]:
            beginSemester = moduleContent["durchfuehrungen"].get("beginSemester")
            endSemester = moduleContent["durchfuehrungen"]["endSemester"]
            if endSemester not in ("HS", "FS"):
                logger.warning("Module %s has no valid term", module["id"])
            elif beginSemester not in ("HS", "FS"):
                module["term"] = endSemester
            elif beginSemester != endSemester:
                module["term"] = "both"
            else:
                module["term"] = endSemester
    else:
        logger.debug("%s has no term", module["id"])


def set_successor_and_predecessor_for_module(module: dict, moduleContent: dict, modules: dict) -> None:
    if "nachfolger" in moduleContent and moduleContent["nachfolger"]["kuerzel"] != moduleContent["kuerzel"]:
        successorModuleId = getIdForModule(moduleContent["nachfolger"]["kuerzel"])
        module["successorModuleId"] = successorModuleId
        if successorModuleId in modules and not modules[successorModuleId]["predecessorModuleId"]:
            modules[successorModuleId]["predecessorModuleId"] = module["id"]
    if "vorgaenger" in moduleContent and moduleContent["vorgaenger"]["kuerzel"] != moduleContent["kuerzel"]:
        predecessorModuleId = getIdForModule(moduleContent["vorgaenger"]["kuerzel"])
        module["predecessorModuleId"] = predecessorModuleId
        if predecessorModuleId in modules and not modules[predecessorModuleId]["successorModuleId"]:
            modules[predecessorModuleId]["successorModuleId"] = module["id"]


def set_recommended_modules_for_module(module: dict, moduleContent: dict, modules: dict) -> None:
    if "empfehlungen" in moduleContent:
        for empfehlung in moduleContent["empfehlungen"]:
            recommendedModuleId = getIdForModule(empfehlung["kuerzel"])
            if recommendedModuleId in modules:
                module["recommendedModuleIds"].add(recommendedModuleId)
    if "voraussetzungen" in moduleContent:
        for voraussetzung in moduleContent["voraussetzungen"]:
            module["recommendedModuleIds"].add(getIdForModule(voraussetzung["kuerzel"]))


def set_deactivated_for_module(module: dict, moduleContent: dict) -> None:
    if "zustand" in moduleContent and moduleContent["zustand"] == "deaktiviert":
        if "durchfuehrungen" not in moduleContent:
            module["isDeactivated"] = True
        if "durchfuehrungen" in moduleContent and "endJahr" in moduleContent["durchfuehrungen"]:
            currentYear = datetime.datetime.today().year
            if moduleContent["durchfuehrungen"]["endJahr"] < currentYear:
                module["isDeactivated"] = True


def overwrite_module_with_data(module: dict) -> None:
    module["isMandatory"] = False
    if module["id"] not in overwrite_module_data:
        return
    for data in overwrite_module_data[module["id"]]:
        module[data[0]] = data[1]


def _remove_legacy_json(path: Path) -> None:
    legacy = path.with_suffix("")
    if legacy.suffix == ".json" and legacy.exists():
        legacy.unlink()


def fetch_data_for_studienordnung(
    url: str,
    output_directory: str,
    additional_module_urls: list[str] | None = None,
    *,
    fetcher: ApiClient,
    modules: dict,
    root: str | Path | None = None,
) -> dict:
    additional_module_urls = additional_module_urls or []
    root_path = Path(root) if root is not None else BASE_DIR
    content = fetcher.get_json(url)
    categories: dict[str, dict] = {}
    focuses: list[dict] = []

    def enrich_module_from_json(module: dict, moduleContent: dict) -> None:
        if "kreditpunkte" in moduleContent and module["ects"] == 0:
            module["ects"] = moduleContent["kreditpunkte"]
        set_term_for_module(module, moduleContent)
        set_successor_and_predecessor_for_module(module, moduleContent, modules)
        set_recommended_modules_for_module(module, moduleContent, modules)
        set_deactivated_for_module(module, moduleContent)
        overwrite_module_with_data(module)

        if "categories" in module:
            for cat in module["categories"]:
                if cat["id"] in categories:
                    categories[cat["id"]]["modules"].append(
                        {"id": module["id"], "name": module["name"], "url": module["url"]}
                    )
                elif cat["id"] == "GWRIKTS":
                    categories["gwr"]["modules"].append(
                        {"id": module["id"], "name": module["name"], "url": module["url"]}
                    )

    kredits = content["kredits"]
    for kredit in kredits:
        category = kredit["kategorien"][0]
        if category["kuerzel"] == "IKTS-help":
            continue
        catId = getIdForCategory(category["kuerzel"])
        categories[catId] = {
            "id": catId,
            "required_ects": kredit["minKredits"],
            "name": category["bezeichnung"],
            "modules": [],
        }

    for zuordnung in content["zuordnungen"]:
        module = create_module(zuordnung)
        if module["id"].startswith("Kat"):
            continue
        if "kategorien" in zuordnung:
            module["categories"] = [
                {"id": getIdForCategory(z["kuerzel"]), "name": z["bezeichnung"], "ects": z["kreditpunkte"]}
                for z in zuordnung["kategorien"]
            ]
            module["ects"] = zuordnung["kategorien"][0]["kreditpunkte"]
        if zuordnung["kuerzel"].endswith("_p"):
            module["name"] += " (Projektarbeit)"
        modules[module["id"]] = module

    for additional_module_url in additional_module_urls:
        try:
            moduleContent = fetcher.get_json(additional_module_url)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not get module %s: %s", additional_module_url, exc)
            continue
        moduleContent["url"] = additional_module_url
        module = create_module(moduleContent)
        matches = [z["kategorien"] for z in moduleContent.get("zuordnungen", []) if z.get("url") == url]
        if not matches:
            logger.warning("No categories found for module %s", module["id"])
            continue
        module["categories"] = [
            {"id": getIdForCategory(c["kuerzel"]), "name": c["bezeichnung"], "ects": c["kreditpunkte"]}
            for c in matches[0]
        ]
        module["ects"] = moduleContent["kreditpunkte"]
        modules[module["id"]] = module

    for module in list(modules.values()):
        try:
            moduleContent = fetcher.get_json(module["url"])
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not get data for %s: %s", module["id"], exc)
            continue
        enrich_module_from_json(module, moduleContent)

    for module in modules.values():
        for recommendedModuleId in module["recommendedModuleIds"]:
            if recommendedModuleId in modules:
                modules[recommendedModuleId]["dependentModuleIds"].add(module["id"])

    for spez in content["spezialisierungen"]:
        focus = {
            "id": spez["kuerzel"],
            "url": spez["url"],
            "name": spez["bezeichnung"],
            "modules": [],
        }
        try:
            focusContent = fetcher.get_json(spez["url"])
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not get focus %s: %s", spez.get("kuerzel"), exc)
            focuses.append(focus)
            continue
        for zuordnung in focusContent["zuordnungen"]:
            moduleId = getIdForModule(zuordnung["kuerzel"])
            if moduleId == "WIoT":
                moduleId = "WsoT"
            if moduleId in modules:
                focus["modules"].append(
                    {"id": moduleId, "name": modules[moduleId]["name"], "url": modules[moduleId]["url"]}
                )
                modules[moduleId]["focuses"].append(
                    {"id": focus["id"], "name": focus["name"], "url": focus["url"]}
                )
        focus["modules"].sort(key=lambda item: item["id"])
        focus["modules"] = list({item["id"]: item for item in focus["modules"]}.values())
        focuses.append(focus)

    idsSet = {module["id"] for module in modules.values()}
    if len(idsSet) != len(modules):
        logger.error("Duplicate module ids detected")
        sys.exit(1)

    categories_list = list(categories.values())
    for category in categories_list:
        category["modules"].sort(key=lambda item: item["id"])
    categories_list.sort(key=lambda item: item["id"])
    focuses.sort(key=lambda item: item["id"])

    out_dir = root_path / output_directory
    out_dir.mkdir(parents=True, exist_ok=True)
    categories_path = out_dir / "categories.json.gz"
    focuses_path = out_dir / "focuses.json.gz"
    save_json(categories_path, categories_list)
    save_json(focuses_path, focuses)
    _remove_legacy_json(categories_path)
    _remove_legacy_json(focuses_path)
    return modules


def refresh_all(
    root: str | Path | None = None,
    *,
    use_cache: bool = True,
    cache_path: str | Path | None = None,
    session: requests.Session | None = None,
) -> dict:
    root_path = Path(root) if root is not None else BASE_DIR
    if cache_path is None:
        cache_path = root_path / "data" / ".api_cache.json.gz"
    fetcher = ApiClient(cache_path=cache_path, use_cache=use_cache, session=session)
    modules: dict = {}
    try:
        fetch_data_for_studienordnung(
            "allStudies/10246_I.json",
            "data23",
            ["allModules/28254_M_MGE.json", "allModules/44037_M_IKBH.json", "allModules/55066_M_IKBD.json"],
            fetcher=fetcher,
            modules=modules,
            root=root_path,
        )
        fetch_data_for_studienordnung(
            "allStudies/10191_I.json",
            "data21",
            ["allModules/28254_M_MGE.json"],
            fetcher=fetcher,
            modules=modules,
            root=root_path,
        )

        for module in modules.values():
            module["categoriesForColoring"] = sorted(category["id"] for category in module["categories"])
            del module["focuses"]
            del module["categories"]

        modules_list = list(modules.values())
        modules_list.sort(key=lambda item: item["id"])
        modules_path = root_path / "data" / "modules.json.gz"
        save_json(modules_path, modules_list)
        _remove_legacy_json(modules_path)
        fetcher.save(prune=True)
        logger.info("Wrote %d modules to %s", len(modules_list), modules_path)
        return {"module_count": len(modules_list)}
    finally:
        fetcher.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh OST module data")
    parser.add_argument("--root", default=str(BASE_DIR), help="Project root directory")
    parser.add_argument("--no-cache", action="store_true", help="Disable API response cache")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    refresh_all(args.root, use_cache=not args.no_cache)


if __name__ == "__main__":
    main()
