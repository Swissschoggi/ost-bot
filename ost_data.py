from __future__ import annotations

import gzip
import json
import os
import random
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
STUDIEN_BASE_URL = "https://studien.ost.ch/"


def _resolve_optional(root: str | Path | None = None) -> Path:
    return Path(root) if root is not None else Path(os.getenv("OST_DATA_ROOT", BASE_DIR))


def _data_root(root: str | Path | None) -> Path:
    return Path(root) if root is not None else Path(os.getenv("OST_DATA_ROOT", BASE_DIR))


def load_json(path: str | Path) -> Any:
    path = Path(path)
    if not path.exists():
        gz = path.with_name(path.name + ".gz")
        if gz.exists():
            path = gz
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle)
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _json_default(value: Any):
    if isinstance(value, set):
        return sorted(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def save_json(path: str | Path, data: Any, *, compress: bool | None = None) -> None:
    path = Path(path)
    if compress is None:
        compress = path.suffix == ".gz"
    payload = json.dumps(
        data,
        ensure_ascii=False,
        separators=(",", ":"),
        default=_json_default,
    ).encode("utf-8")
    if compress:
        payload = gzip.compress(payload, compresslevel=9, mtime=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(payload)
    os.replace(tmp, path)


def _load_optional(path: str | Path) -> Any:
    try:
        return load_json(path)
    except FileNotFoundError:
        return None


class ModuleRepository:
    def __init__(self, modules: list[dict], categories: list[dict], focuses: list[dict], study_order: str = "21"):
        self.modules = modules
        self.categories = categories
        self.focuses = focuses
        self.study_order = study_order
        self._by_id = {str(module.get("id", "")).casefold(): module for module in modules}
        self._module_categories: dict[str, list[dict]] = {}
        self._module_focuses: dict[str, list[dict]] = {}
        self._category_by_id = {str(category.get("id", "")).casefold(): category for category in categories}
        self._focus_by_id = {str(focus.get("id", "")).casefold(): focus for focus in focuses}

        for category in categories:
            for entry in category.get("modules", []):
                module_id = str(entry.get("id", "")).casefold()
                if module_id:
                    self._module_categories.setdefault(module_id, []).append(category)

        for focus in focuses:
            for entry in focus.get("modules", []):
                module_id = str(entry.get("id", "")).casefold()
                if module_id:
                    self._module_focuses.setdefault(module_id, []).append(focus)

    def get_module(self, identifier: str | None) -> dict | None:
        if not identifier:
            return None
        return self._by_id.get(str(identifier).strip().casefold())

    def get_category(self, identifier: str | None) -> dict | None:
        if not identifier:
            return None
        key = str(identifier).strip().casefold()
        if key in self._category_by_id:
            return self._category_by_id[key]
        return _resolve_named(self.categories, identifier)

    def get_focus(self, identifier: str | None) -> dict | None:
        if not identifier:
            return None
        key = str(identifier).strip().casefold()
        if key in self._focus_by_id:
            return self._focus_by_id[key]
        return _resolve_named(self.focuses, identifier)

    def module_categories(self, module_id: str) -> list[dict]:
        return self._module_categories.get(str(module_id).casefold(), [])

    def module_focuses(self, module_id: str) -> list[dict]:
        return self._module_focuses.get(str(module_id).casefold(), [])


def load_repository(root: str | Path | None = None, study_order: str | None = None) -> ModuleRepository:
    root_path = _data_root(root)
    order = study_order or os.getenv("STUDY_ORDER", "21")
    modules = load_json(root_path / "data" / "modules.json")
    categories = load_json(root_path / f"data{order}" / "categories.json")
    focuses = load_json(root_path / f"data{order}" / "focuses.json")
    return ModuleRepository(modules, categories, focuses, study_order=order)


def _resolve_named(items: list[dict], identifier: str | None) -> dict | None:
    if not identifier:
        return None
    key = str(identifier).strip().casefold()
    for item in items:
        if str(item.get("id", "")).casefold() == key or str(item.get("name", "")).casefold() == key:
            return item
    for item in items:
        if key in str(item.get("name", "")).casefold() or key in str(item.get("id", "")).casefold():
            return item
    return None


def search_modules(repo: ModuleRepository, query: str, limit: int = 25) -> list[dict]:
    text = (query or "").strip().casefold()
    if not text:
        return []
    tokens = [token for token in text.replace(",", " ").split() if token]
    scored: list[tuple[int, str, dict]] = []

    for module in repo.modules:
        module_id = str(module.get("id", ""))
        name = str(module.get("name", ""))
        category_text = " ".join(
            f"{category.get('name', '')} {category.get('id', '')}"
            for category in repo.module_categories(module_id)
        )
        focus_text = " ".join(
            f"{focus.get('name', '')} {focus.get('id', '')}" for focus in repo.module_focuses(module_id)
        )
        haystack = " ".join((module_id, name, category_text, focus_text)).casefold()
        if not all(token in haystack for token in tokens):
            continue

        score = 0
        module_key = module_id.casefold()
        name_key = name.casefold()
        if text == module_key:
            score += 1000
        if text == name_key:
            score += 900
        if module_key.startswith(text):
            score += 500
        if name_key.startswith(text):
            score += 400
        if text in module_key:
            score += 150
        if text in name_key:
            score += 120
        if any(token in module_key or token in name_key for token in tokens):
            score += 20
        if module.get("isDeactivated"):
            score -= 5
        scored.append((score, module_key, module))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:limit]]


def autocomplete_modules(repo: ModuleRepository, query: str, limit: int = 25) -> list[dict]:
    if not (query or "").strip():
        modules = [module for module in repo.modules if not module.get("isDeactivated")]
        modules.sort(key=lambda module: (not module.get("isMandatory"), str(module.get("id", "")).casefold()))
        return modules[:limit]
    return search_modules(repo, query, limit=limit)


def modules_for_entries(repo: ModuleRepository, entries: list) -> list[dict]:
    modules: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        module_id = entry.get("id") if isinstance(entry, dict) else entry
        if not module_id:
            continue
        key = str(module_id).casefold()
        if key in seen:
            continue
        module = repo.get_module(module_id)
        if module is not None:
            modules.append(module)
            seen.add(key)
    return modules


def category_stats(repo: ModuleRepository, category: dict) -> tuple[int, list[dict], list[dict]]:
    modules = modules_for_entries(repo, category.get("modules", []))
    active = [module for module in modules if not module.get("isDeactivated")]
    total_ects = sum(int(module.get("ects") or 0) for module in active)
    return total_ects, active, modules


def focus_stats(repo: ModuleRepository, focus: dict) -> tuple[int, list[dict], list[dict]]:
    modules = modules_for_entries(repo, focus.get("modules", []))
    active = [module for module in modules if not module.get("isDeactivated")]
    total_ects = sum(int(module.get("ects") or 0) for module in active)
    return total_ects, active, modules


def module_chain(repo: ModuleRepository, module_id: str, key: str = "predecessorModuleId", max_length: int = 8) -> list[dict]:
    chain: list[dict] = []
    seen: set[str] = set()
    current = repo.get_module(module_id)
    while current is not None and len(chain) < max_length:
        key_id = str(current.get("id", "")).casefold()
        if key_id in seen:
            break
        seen.add(key_id)
        chain.append(current)
        next_id = current.get(key)
        current = repo.get_module(next_id) if next_id else None
    if key == "predecessorModuleId":
        chain.reverse()
    return chain


def default_term_for_date(today: date | None = None) -> str:
    current = today or date.today()
    return "FS" if 2 <= current.month <= 7 else "HS"


def _term_other(term: str) -> str:
    return "FS" if term == "HS" else "HS"


def build_semester_plan(
    repo: ModuleRepository,
    start_term: str | None = None,
    semester_count: int = 4,
    focus: str | None = None,
    ects_per_semester: int = 30,
) -> dict:
    start = (start_term or default_term_for_date()).upper()
    if start not in ("HS", "FS"):
        raise ValueError("start_term muss HS oder FS sein")
    semester_count = max(1, min(int(semester_count), 12))
    ects_per_semester = max(1, int(ects_per_semester))

    module_map = {
        str(module.get("id", "")).casefold(): module
        for module in repo.modules
        if not module.get("isDeactivated")
    }
    all_deps: dict[str, set[str]] = {module_id: set() for module_id in module_map}
    for module_id, module in module_map.items():
        predecessor = module.get("predecessorModuleId")
        if predecessor:
            predecessor_id = str(predecessor).casefold()
            if predecessor_id in module_map and predecessor_id != module_id:
                all_deps[module_id].add(predecessor_id)
        successor = module.get("successorModuleId")
        if successor:
            successor_id = str(successor).casefold()
            if successor_id in module_map and successor_id != module_id:
                all_deps[successor_id].add(module_id)

    focus_obj = None
    if focus:
        focus_obj = repo.get_focus(focus)
        if focus_obj is None:
            raise ValueError(f"Unbekannter Schwerpunkt: {focus}")
        selected: set[str] = set()
        stack = [
            str(entry.get("id", "")).casefold()
            for entry in focus_obj.get("modules", [])
            if str(entry.get("id", "")).casefold() in module_map
        ]
        while stack:
            module_id = stack.pop()
            if module_id in selected:
                continue
            selected.add(module_id)
            stack.extend(all_deps.get(module_id, ()))
        candidate_ids = selected
    else:
        candidate_ids = set(module_map)

    candidates = {module_id: module_map[module_id] for module_id in candidate_ids}
    deps = {
        module_id: {dep for dep in all_deps.get(module_id, ()) if dep in candidate_ids}
        for module_id in candidate_ids
    }

    depth_cache: dict[str, int] = {}

    def depth(module_id: str, visiting: set[str] | None = None) -> int:
        if module_id in depth_cache:
            return depth_cache[module_id]
        visiting = set() if visiting is None else visiting
        if module_id in visiting:
            return 0
        visiting.add(module_id)
        value = 0
        for dep in deps.get(module_id, ()):
            value = max(value, depth(dep, visiting) + 1)
        visiting.discard(module_id)
        depth_cache[module_id] = value
        return value

    placed: set[str] = set()
    unplaced = set(candidate_ids)
    semesters: list[dict] = []

    for index in range(1, semester_count + 1):
        term = start if index % 2 == 1 else _term_other(start)
        eligible = []
        for module_id in unplaced:
            module = candidates[module_id]
            module_term = str(module.get("term") or "").strip()
            if module_term not in (term, "both", ""):
                continue
            if deps.get(module_id, set()) - placed:
                continue
            eligible.append(module_id)
        eligible.sort(
            key=lambda module_id: (
                not candidates[module_id].get("isMandatory"),
                depth(module_id),
                int(candidates[module_id].get("ects") or 0),
                module_id,
            )
        )
        chosen: list[str] = []
        semester_ects = 0
        for module_id in eligible:
            ects = int(candidates[module_id].get("ects") or 0)
            if chosen and semester_ects + ects > ects_per_semester:
                continue
            chosen.append(module_id)
            semester_ects += ects
            placed.add(module_id)
            unplaced.discard(module_id)
        semesters.append(
            {
                "semester": index,
                "term": term,
                "modules": [candidates[module_id] for module_id in chosen],
                "module_ids": chosen,
                "ects": semester_ects,
            }
        )

    leftover = [candidates[module_id] for module_id in sorted(unplaced)]
    return {
        "start_term": start,
        "focus": focus_obj,
        "semesters": semesters,
        "leftover": leftover,
        "total_planned_ects": sum(semester["ects"] for semester in semesters),
        "candidate_count": len(candidates),
    }


def quotes_path(root: str | Path | None = None) -> Path:
    if root is None and os.getenv("OST_QUOTES_FILE"):
        return Path(os.environ["OST_QUOTES_FILE"])
    return _resolve_optional(root) / "data" / "quotes.json.gz"


def load_quotes(root: str | Path | None = None) -> list[dict]:
    data = _load_optional(quotes_path(root))
    return data if isinstance(data, list) else []


def add_quote(
    quote: str,
    professor: str,
    course: str | None = None,
    date_text: str | None = None,
    *,
    author_id: int | str | None = None,
    root: str | Path | None = None,
) -> dict:
    quote_text = (quote or "").strip()
    professor_text = (professor or "").strip()
    if not quote_text:
        raise ValueError("Zitat darf nicht leer sein")
    if not professor_text:
        raise ValueError("Professor darf nicht leer sein")
    entry = {
        "quote": quote_text,
        "professor": professor_text,
        "course": (course or "").strip() or None,
        "date": (date_text or "").strip() or None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "author_id": str(author_id) if author_id is not None else None,
    }
    quotes = load_quotes(root)
    quotes.append(entry)
    save_json(quotes_path(root), quotes)
    return entry


def random_quote(quotes: list[dict], rng: random.Random | None = None) -> dict | None:
    if not quotes:
        return None
    generator = rng or random
    return generator.choice(quotes)


def local_timezone(tz_name: str | None = None) -> ZoneInfo:
    return ZoneInfo(tz_name or os.getenv("TIMEZONE", "Europe/Zurich"))


def parse_datetime_input(text: str, tz_name: str | None = None) -> datetime:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Datum darf nicht leer sein")
    formats = (
        "%Y-%m-%d %H:%M",
        "%d.%m.%Y %H:%M",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
        "%d.%m.%Y",
    )
    parsed = None
    for fmt in formats:
        try:
            parsed = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        raise ValueError("Format: YYYY-MM-DD HH:MM oder DD.MM.YYYY HH:MM")
    if len(raw) <= 10 and parsed.hour == 0 and parsed.minute == 0:
        parsed = parsed.replace(hour=9)
    return parsed.replace(tzinfo=local_timezone(tz_name)).astimezone(timezone.utc)


def format_datetime_local(value: str | datetime, tz_name: str | None = None) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(local_timezone(tz_name)).strftime("%d.%m.%Y %H:%M")


def reminders_path(root: str | Path | None = None) -> Path:
    if root is None and os.getenv("OST_REMINDERS_FILE"):
        return Path(os.environ["OST_REMINDERS_FILE"])
    return _resolve_optional(root) / "data" / "reminders.json.gz"


def load_reminders(root: str | Path | None = None) -> list[dict]:
    data = _load_optional(reminders_path(root))
    return data if isinstance(data, list) else []


def save_reminders(reminders: list[dict], root: str | Path | None = None) -> None:
    save_json(reminders_path(root), reminders)


def add_reminder(
    user_id: int | str,
    channel_id: int | str,
    text: str,
    due: datetime,
    *,
    guild_id: int | str | None = None,
    root: str | Path | None = None,
) -> dict:
    reminder_text = (text or "").strip()
    if not reminder_text:
        raise ValueError("Text darf nicht leer sein")
    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    else:
        due = due.astimezone(timezone.utc)
    reminders = load_reminders(root)
    next_id = max((int(reminder.get("id", 0)) for reminder in reminders), default=0) + 1
    entry = {
        "id": next_id,
        "user_id": str(user_id),
        "channel_id": str(channel_id),
        "guild_id": str(guild_id) if guild_id is not None else None,
        "text": reminder_text,
        "due": due.isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    reminders.append(entry)
    save_reminders(reminders, root)
    return entry


def split_due_reminders(reminders: list[dict], now: datetime | None = None) -> tuple[list[dict], list[dict]]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    due: list[dict] = []
    remaining: list[dict] = []
    for reminder in reminders:
        try:
            due_at = datetime.fromisoformat(str(reminder.get("due")))
        except (TypeError, ValueError):
            continue
        if due_at.tzinfo is None:
            due_at = due_at.replace(tzinfo=timezone.utc)
        if due_at <= current:
            due.append(reminder)
        else:
            remaining.append(reminder)
    return due, remaining


def list_reminders_for_user(user_id: int | str, root: str | Path | None = None) -> list[dict]:
    key = str(user_id)
    reminders = [reminder for reminder in load_reminders(root) if str(reminder.get("user_id")) == key]
    reminders.sort(key=lambda reminder: str(reminder.get("due", "")))
    return reminders


def delete_reminder(reminder_id: int, user_id: int | str | None = None, root: str | Path | None = None) -> bool:
    reminders = load_reminders(root)
    kept = []
    removed = False
    for reminder in reminders:
        matches = int(reminder.get("id", -1)) == int(reminder_id)
        if user_id is not None:
            matches = matches and str(reminder.get("user_id")) == str(user_id)
        if matches and not removed:
            removed = True
            continue
        kept.append(reminder)
    if removed:
        save_reminders(kept, root)
    return removed
