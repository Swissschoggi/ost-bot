import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.app_commands.translator import TranslationContextTypes, locale_str
from discord.enums import Locale
from discord.ext import commands, tasks
from discord.ui import Button, View
from dotenv import load_dotenv

import crawler
import ost_data

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
QUOTE_CHANNEL_ID = int(os.getenv("QUOTE_CHANNEL_ID", "1450446958257897555") or 0)
SYNC_COMMANDS = os.getenv("SYNC_COMMANDS", "1").lower() not in ("0", "false", "no")
REFRESH_INTERVAL_HOURS = float(os.getenv("REFRESH_INTERVAL_HOURS", "24") or 0)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ost-bot")

intents = discord.Intents.default()


class OSTBot(commands.Bot):
    async def setup_hook(self):
        global repo
        await setup_translator(self.tree)
        repo = await asyncio.to_thread(ost_data.load_repository)
        logger.info("Loaded %d modules from study order %s", len(repo.modules), repo.study_order)
        if SYNC_COMMANDS:
            try:
                synced = await self.tree.sync()
                logger.info("Synced %d commands", len(synced))
            except Exception:
                logger.exception("Failed to sync commands")
        reminder_loop.start()
        if REFRESH_INTERVAL_HOURS > 0:
            refresh_data_loop.start()


bot = OSTBot(command_prefix="/", intents=intents, help_command=None)
STARTED_AT = datetime.now(timezone.utc)
repo: Optional[ost_data.ModuleRepository] = None
last_refresh: Optional[datetime] = None
last_refresh_error: Optional[str] = None
refresh_lock = asyncio.Lock()

TRANSLATIONS = {
    "cmd.faq": "Frequently asked questions and important links",
    "cmd.modul_suche": "Search for a module",
    "opt.modulname": "Name, code, category or focus",
    "cmd.modul_info": "Show module details, prerequisites and successors",
    "opt.modul": "Module code or name",
    "cmd.fokus": "Show modules in a focus area",
    "opt.fokus": "Focus area name or code",
    "cmd.kategorie": "Show modules in a category with ECTS overview",
    "opt.kategorie": "Category name or code",
    "cmd.semesterplan": "Build a semester plan suggestion",
    "opt.start": "Starting term: HS or FS (default: current term)",
    "opt.fokus_opt": "Optional focus area",
    "opt.semester": "Number of semesters",
    "opt.ects": "Maximum ECTS per semester",
    "cmd.quote.add": "Add a professor quote",
    "opt.quote": "The quote text",
    "opt.professor": "Professor's name",
    "opt.course": "Related course (optional)",
    "opt.date": "Date this was said (optional)",
    "cmd.quote.random": "Show a random professor quote",
    "cmd.quote.list": "List recent professor quotes",
    "opt.anzahl": "Number of quotes",
    "cmd.reminder.add": "Create a reminder",
    "opt.when": "Date/time, e.g. 2026-12-24 18:00 or 24.12.2026 18:00",
    "opt.text": "Reminder text",
    "cmd.reminder.list": "List your reminders",
    "cmd.reminder.delete": "Delete one of your reminders",
    "opt.reminder_id": "Reminder ID",
    "cmd.health": "Bot status and data information",
}


class BotTranslator(app_commands.Translator):
    async def translate(self, string: locale_str, locale: Locale, context: TranslationContextTypes) -> Optional[str]:
        if locale not in (Locale.english, Locale.british_english):
            return None
        return TRANSLATIONS.get(string.key)


async def setup_translator(tree: app_commands.CommandTree) -> None:
    translator = BotTranslator()
    setter = getattr(tree, "set_translator", None)
    if setter is not None:
        try:
            result = setter(translator)
            if asyncio.iscoroutine(result):
                await result
            return
        except Exception:
            logger.exception("set_translator failed, falling back to attribute assignment")
    tree.translator = translator


def get_repo() -> ost_data.ModuleRepository:
    if repo is None:
        raise RuntimeError("Module data is not loaded yet")
    return repo


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def module_url(module: dict) -> str:
    url = str(module.get("url") or "")
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return f"{ost_data.STUDIEN_BASE_URL}{url.lstrip('/')}"


def relative_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return f"{ost_data.STUDIEN_BASE_URL}{url.lstrip('/')}"


def term_label(term: Optional[str], short: bool = False) -> str:
    value = (term or "").strip()
    if short:
        return {"HS": "HS", "FS": "FS", "both": "HS+FS"}.get(value, "?")
    return {
        "HS": "HS (Herbstsemester)",
        "FS": "FS (Frühjahrssemester)",
        "both": "HS + FS",
    }.get(value, "Unbekannt")


def module_link(module: dict) -> str:
    name = str(module.get("name", ""))
    module_id = str(module.get("id", ""))
    return f"[{name} ({module_id})]({module_url(module)})"


def ids_to_links(repo_obj: ost_data.ModuleRepository, ids: list, max_items: int = 6) -> str:
    parts: list[str] = []
    values = list(ids)
    for module_id in values[:max_items]:
        module = repo_obj.get_module(str(module_id))
        parts.append(module_link(module) if module is not None else str(module_id))
    if len(values) > max_items:
        parts.append(f"+{len(values) - max_items} weitere")
    return truncate(", ".join(parts), 1024)


def build_module_embed(repo_obj: ost_data.ModuleRepository, module: dict) -> discord.Embed:
    color = discord.Color.purple() if module.get("isMandatory") else discord.Color.blue()
    if module.get("isDeactivated"):
        color = discord.Color.dark_grey()
    embed = discord.Embed(
        title=f"{module.get('name', '')} ({module.get('id', '')})",
        url=module_url(module),
        color=color,
    )
    embed.add_field(name="ECTS", value=str(module.get("ects", 0)), inline=True)
    embed.add_field(name="Semester", value=truncate(term_label(module.get("term")), 1024), inline=True)
    statuses = []
    if module.get("isMandatory"):
        statuses.append("Pflichtmodul")
    if module.get("isDeactivated"):
        statuses.append("Deaktiviert")
    if not statuses:
        statuses.append("Wahlmodul")
    embed.add_field(name="Status", value=", ".join(statuses), inline=True)

    predecessor_id = module.get("predecessorModuleId")
    if predecessor_id:
        predecessor = repo_obj.get_module(predecessor_id)
        value = module_link(predecessor) if predecessor is not None else str(predecessor_id)
        embed.add_field(name="Voraussetzung", value=truncate(value, 1024), inline=True)

    successor_id = module.get("successorModuleId")
    if successor_id:
        successor = repo_obj.get_module(successor_id)
        value = module_link(successor) if successor is not None else str(successor_id)
        embed.add_field(name="Folgemodul", value=truncate(value, 1024), inline=True)

    categories = repo_obj.module_categories(str(module.get("id", "")))
    if categories:
        names = ", ".join(str(category.get("name", "")) for category in categories)
        embed.add_field(name="Kategorien", value=truncate(names, 1024), inline=False)

    focuses = repo_obj.module_focuses(str(module.get("id", "")))
    if focuses:
        names = ", ".join(str(focus.get("name", "")) for focus in focuses)
        embed.add_field(name="Schwerpunkte", value=truncate(names, 1024), inline=False)

    recommended = module.get("recommendedModuleIds") or []
    if recommended:
        embed.add_field(
            name="Empfohlene Module",
            value=ids_to_links(repo_obj, recommended),
            inline=False,
        )

    dependents = module.get("dependentModuleIds") or []
    if dependents:
        embed.add_field(
            name="Empfohlen für",
            value=ids_to_links(repo_obj, dependents),
            inline=False,
        )

    predecessor_chain = ost_data.module_chain(repo_obj, str(module.get("id", "")), "predecessorModuleId")
    if len(predecessor_chain) > 1:
        value = " → ".join(module_link(item) for item in predecessor_chain)
        embed.add_field(name="Voraussetzungskette", value=truncate(value, 1024), inline=False)

    successor_chain = ost_data.module_chain(repo_obj, str(module.get("id", "")), "successorModuleId")
    if len(successor_chain) > 1:
        value = " → ".join(module_link(item) for item in successor_chain)
        embed.add_field(name="Folgenkette", value=truncate(value, 1024), inline=False)

    if module.get("isDeactivated"):
        embed.add_field(
            name="Hinweis",
            value="Dieses Modul ist deaktiviert und wird möglicherweise nicht mehr angeboten.",
            inline=False,
        )
    return embed


def add_module_list_fields(embed: discord.Embed, modules: list[dict], *, chunk_size: int = 8, max_fields: int = 12) -> None:
    if not modules:
        embed.description = "Keine Module gefunden."
        return
    limit = chunk_size * max_fields
    shown = modules[:limit]
    for start in range(0, len(shown), chunk_size):
        chunk = shown[start : start + chunk_size]
        lines = []
        for module in chunk:
            line = f"• {module_link(module)} — {int(module.get('ects') or 0)} ECTS"
            if module.get("term"):
                line += f" [{module['term']}]"
            if module.get("isMandatory"):
                line += " *"
            lines.append(line)
        if len(modules) > chunk_size:
            field_name = f"Module {start + 1}–{start + len(chunk)}"
        else:
            field_name = "Module"
        embed.add_field(name=field_name, value=truncate("\n".join(lines), 1024), inline=False)
    if len(modules) > limit:
        embed.set_footer(text=f"… und {len(modules) - limit} weitere Module")


def build_quote_embed(entry: dict) -> discord.Embed:
    embed = discord.Embed(
        title="Professor's Wisdom",
        description=truncate(f"\"{entry.get('quote', '')}\"", 4096),
        color=discord.Color.purple(),
    )
    embed.add_field(name="Professor", value=truncate(str(entry.get("professor", "")), 1024), inline=True)
    if entry.get("course"):
        embed.add_field(name="Course", value=truncate(str(entry["course"]), 1024), inline=True)
    if entry.get("date"):
        embed.add_field(name="Date", value=truncate(str(entry["date"]), 1024), inline=True)
    return embed


class ModuleSelect(discord.ui.Select):
    def __init__(self, repo_obj: ost_data.ModuleRepository, matches: list[dict]):
        options = []
        for module in matches[:25]:
            label = truncate(f"{module.get('name', '')} ({module.get('id', '')})", 100)
            description = truncate(
                f"{int(module.get('ects') or 0)} ECTS • {term_label(module.get('term'), short=True)}",
                100,
            )
            options.append(
                discord.SelectOption(
                    label=label,
                    value=str(module.get("id", ""))[:100],
                    description=description,
                )
            )
        super().__init__(placeholder="Modul auswählen", min_values=1, max_values=1, options=options)
        self.repo_obj = repo_obj

    async def callback(self, interaction: discord.Interaction) -> None:
        module = self.repo_obj.get_module(self.values[0])
        if module is None:
            await interaction.response.send_message("Modul nicht gefunden.", ephemeral=True)
            return
        await interaction.response.edit_message(embed=build_module_embed(self.repo_obj, module), view=self.view)


class ModuleSelectView(View):
    def __init__(self, repo_obj: ost_data.ModuleRepository, matches: list[dict]):
        super().__init__(timeout=180)
        self.add_item(ModuleSelect(repo_obj, matches))


embed = discord.Embed(
    title="OST Study Information",
    description="Important links and resources for your studies at OST",
    color=discord.Color.purple(),
)
embed.add_field(
    name="Lost university",
    value="[LOST.University](https://lost.university)\nPlan your Semester",
    inline=False,
)
embed.add_field(
    name="Unterricht",
    value="[Unterricht](https://unterricht.ost.ch)\nAdministrative matters, grades, and timetables",
    inline=False,
)
embed.add_field(
    name="Studentenportal",
    value="[Studentenportal.ch](https://studentenportal.ch/)\nAlte Prüfungen, Zusammenfassungen, Dozentenbewertungen, Events und mehr.",
    inline=False,
)
embed.add_field(
    name="Bibliothek",
    value="[Bibliothek](https://www.ost.ch/de/die-ost/bibliothek)\nAlle Informationen zur Bibliothek, besonders hilfreich sind Swisscovery und Book a Librarian.",
    inline=False,
)
embed.add_field(
    name="Sportangebote",
    value="[Sports](https://www.ost.ch/de/die-ost/services/sport-an-der-ost)\nAlle Sportangebote der OST",
    inline=False,
)
embed.add_field(
    name="OST ICT-Wiki",
    value="[ICT-Wiki](https://wiki.ost.ch/pages/releaseview.action?spaceKey=IOW&title=OST+ICT+Wiki)\nAlle Informationen zur OST IT-Infrastruktur",
    inline=False,
)
embed.add_field(
    name="Wohnungsbörse",
    value="[Wohnungsbörse](https://www.ost.ch/de/die-ost/campus/campus-rapperswil-jona/wohnen/wohnungsboerse)",
    inline=False,
)
embed.add_field(
    name="Tutorat",
    value="Ihr bekommt ein Mail im ersten Semester mit Informationen zum Tutorat",
    inline=False,
)
embed.set_footer(text="OST Bot • Your study assistant")

embed_anleitung = discord.Embed(
    title="Schritt-für-Schritt: Modulanmeldung an der OST",
    description="Ein vollständiger Leitfaden.",
    color=discord.Color.purple(),
)
embed_anleitung.add_field(
    name="**Schritt 1: Module auswählen**",
    value=(
        "1. Gehe zur **Modulanmeldung**:\n"
        "   Next Semester --> Module --> An/Abmelden\n\n"
        "2. Wähle die Module aus, die du belegen möchtest. Orientiere dich dabei an:\n"
        "   • Dem **Musterstundenplan** für deinen Studiengang:\n"
        "     Nächstes Semester --> Stundenplan --> Musterstundenplan erstellen\n\n"
        "     *IV steht für Informatik Vollzeit, IT für Informatik Teilzeit, usw.*\n\n"
        "**Tipp:** Überprüfe die Voraussetzungen für jedes Modul auf LOST."
    ),
    inline=False,
)
embed_anleitung.add_field(
    name="**Schritt 2: Stundenplan erstellen (2. Anmeldephase)**",
    value=(
        "1. Sobald die **zweite Anmeldephase** startet, gehe direkt zu:\n"
        "   Next Semester --> Stundenplan --> Erstellen\n\n"
        "2. Erstelle deinen persönlichen Stundenplan **SO SCHNELL WIE MÖGLICH**.\n"
        "3. Nutze den **Musterstundenplan aus Schritt 1** als Referenz, um Konflikte zu vermeiden.\n\n"
        "**Wichtiger Hinweis:** Viele Kurse haben begrenzte Platzzahlen."
    ),
    inline=False,
)
embed_anleitung.set_footer(
    text="Diese Anleitung dient nur der Information. Verbindliche Regelungen findest du in den offiziellen OST Dokumenten."
)

embed_pruefungen = discord.Embed(
    title="Prüfungen & Noten",
    description="Wichtige Anlaufstellen rund um Prüfungen und Leistungsnachweise.",
    color=discord.Color.purple(),
)
embed_pruefungen.add_field(
    name="Prüfungsanmeldung & Termine",
    value="Termine und Anmeldung findest du im [Unterricht](https://unterricht.ost.ch) unter den jeweiligen Modulen.",
    inline=False,
)
embed_pruefungen.add_field(
    name="Alte Prüfungen & Zusammenfassungen",
    value="Auf [Studentenportal.ch](https://studentenportal.ch/) findest du Erfahrungsberichte und Lernmaterial.",
    inline=False,
)
embed_pruefungen.add_field(
    name="Noten & Bescheide",
    value="Offizielle Noten und Bescheide werden über [Unterricht](https://unterricht.ost.ch) bereitgestellt.",
    inline=False,
)

embed_it = discord.Embed(
    title="IT, WLAN & Campus-IT",
    description="Hilfe zur OST IT-Infrastruktur.",
    color=discord.Color.purple(),
)
embed_it.add_field(
    name="OST ICT-Wiki",
    value="[ICT-Wiki](https://wiki.ost.ch/pages/releaseview.action?spaceKey=IOW&title=OST+ICT+Wiki)\nEinrichtung von WLAN, VPN, Mail und Campus-Software.",
    inline=False,
)
embed_it.add_field(
    name="Passwort & Zugänge",
    value="Zugänge zu Unterricht und LOST nutzen dein OST-Login. Bei Problemen wende dich an den ICT-Support.",
    inline=False,
)

embed_leben = discord.Embed(
    title="Campus, Wohnen & Freizeit",
    description="Rund ums Studieren an der OST.",
    color=discord.Color.purple(),
)
embed_leben.add_field(
    name="Sport",
    value="[Sportangebote der OST](https://www.ost.ch/de/die-ost/services/sport-an-der-ost)",
    inline=False,
)
embed_leben.add_field(
    name="Wohnen",
    value="[Wohnungsbörse](https://www.ost.ch/de/die-ost/campus/campus-rapperswil-jona/wohnen/wohnungsboerse)",
    inline=False,
)
embed_leben.add_field(
    name="Bibliothek",
    value="[Bibliothek](https://www.ost.ch/de/die-ost/bibliothek)\nSwisscovery und Book a Librarian.",
    inline=False,
)


class FAQView(View):
    def __init__(self):
        super().__init__(timeout=300)

    @discord.ui.button(label="Modulanmeldung", style=discord.ButtonStyle.primary)
    async def module_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embeds=[embed_anleitung], ephemeral=True)

    @discord.ui.button(label="Wichtige Links", style=discord.ButtonStyle.primary)
    async def links_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embeds=[embed], ephemeral=True)

    @discord.ui.button(label="Prüfungen", style=discord.ButtonStyle.secondary)
    async def exams_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embeds=[embed_pruefungen], ephemeral=True)

    @discord.ui.button(label="IT & WLAN", style=discord.ButtonStyle.secondary)
    async def it_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embeds=[embed_it], ephemeral=True)

    @discord.ui.button(label="Campus & Wohnen", style=discord.ButtonStyle.secondary)
    async def life_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embeds=[embed_leben], ephemeral=True)

    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True


async def module_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    repo_obj = get_repo()
    matches = ost_data.autocomplete_modules(repo_obj, current, limit=25)
    return [
        app_commands.Choice(
            name=truncate(f"{module.get('name', '')} ({module.get('id', '')})", 100),
            value=str(module.get("id", ""))[:100],
        )
        for module in matches
    ]


async def focus_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    repo_obj = get_repo()
    query = (current or "").strip().casefold()
    items = [
        focus
        for focus in repo_obj.focuses
        if not query
        or query in str(focus.get("name", "")).casefold()
        or query in str(focus.get("id", "")).casefold()
    ]
    return [
        app_commands.Choice(
            name=truncate(f"{focus.get('name', '')} ({focus.get('id', '')})", 100),
            value=str(focus.get("id", ""))[:100],
        )
        for focus in items[:25]
    ]


async def category_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    repo_obj = get_repo()
    query = (current or "").strip().casefold()
    items = [
        category
        for category in repo_obj.categories
        if not query
        or query in str(category.get("name", "")).casefold()
        or query in str(category.get("id", "")).casefold()
    ]
    return [
        app_commands.Choice(
            name=truncate(f"{category.get('name', '')} ({category.get('id', '')})", 100),
            value=str(category.get("id", ""))[:100],
        )
        for category in items[:25]
    ]


async def respond_with_module_matches(
    interaction: discord.Interaction,
    repo_obj: ost_data.ModuleRepository,
    matches: list[dict],
    query: str,
) -> None:
    if not matches:
        await interaction.response.send_message(
            f"Kein Modul gefunden für „{truncate(query, 200)}“.",
            ephemeral=True,
        )
        return
    if len(matches) == 1:
        await interaction.response.send_message(embed=build_module_embed(repo_obj, matches[0]))
        return
    view = ModuleSelectView(repo_obj, matches)
    embed_select = discord.Embed(
        title="Modulsuche",
        description=f"{len(matches)} Treffer. Wähle ein Modul aus.",
        color=discord.Color.blue(),
    )
    await interaction.response.send_message(embed=embed_select, view=view)


@bot.tree.command(name="faq", description=locale_str("Häufige Fragen und wichtige Links", key="cmd.faq"))
async def faq(interaction: discord.Interaction):
    embed_faq = discord.Embed(
        title="Häufige Fragen (FAQ)",
        description="Wähle ein Thema:",
        color=0x7289DA,
    )
    await interaction.response.send_message(embed=embed_faq, view=FAQView(), ephemeral=True)


@bot.tree.command(name="modul_suche", description=locale_str("Suche nach einem Modul", key="cmd.modul_suche"))
@app_commands.describe(modulname=locale_str("Name, Kürzel, Kategorie oder Schwerpunkt", key="opt.modulname"))
@app_commands.autocomplete(modulname=module_autocomplete)
async def modul_suche(interaction: discord.Interaction, modulname: str):
    repo_obj = get_repo()
    matches = ost_data.search_modules(repo_obj, modulname, limit=25)
    await respond_with_module_matches(interaction, repo_obj, matches, modulname)


@bot.tree.command(
    name="modul_info",
    description=locale_str("Zeigt Details, Voraussetzungen und Folgemodule", key="cmd.modul_info"),
)
@app_commands.describe(modul=locale_str("Modul-ID oder Name", key="opt.modul"))
@app_commands.autocomplete(modul=module_autocomplete)
async def modul_info(interaction: discord.Interaction, modul: str):
    repo_obj = get_repo()
    key = (modul or "").strip().casefold()
    exact = next(
        (
            module
            for module in repo_obj.modules
            if str(module.get("id", "")).casefold() == key or str(module.get("name", "")).casefold() == key
        ),
        None,
    )
    matches = [exact] if exact is not None else ost_data.search_modules(repo_obj, modul, limit=25)
    await respond_with_module_matches(interaction, repo_obj, matches, modul)


@bot.tree.command(name="fokus", description=locale_str("Zeigt Module eines Schwerpunkts", key="cmd.fokus"))
@app_commands.describe(fokus=locale_str("Name oder Kürzel des Schwerpunkts", key="opt.fokus"))
@app_commands.autocomplete(fokus=focus_autocomplete)
async def fokus_command(interaction: discord.Interaction, fokus: str):
    repo_obj = get_repo()
    focus = repo_obj.get_focus(fokus)
    if focus is None:
        available = ", ".join(str(item.get("name", "")) for item in repo_obj.focuses)
        await interaction.response.send_message(
            f"Schwerpunkt nicht gefunden. Verfügbar: {truncate(available, 1500)}",
            ephemeral=True,
        )
        return
    total_ects, active_modules, all_modules = ost_data.focus_stats(repo_obj, focus)
    embed_focus = discord.Embed(
        title=f"Schwerpunkt: {focus.get('name', '')}",
        url=relative_url(focus.get("url")),
        color=discord.Color.purple(),
    )
    embed_focus.add_field(name="ECTS (aktiv)", value=str(total_ects), inline=True)
    embed_focus.add_field(name="Module", value=str(len(active_modules)), inline=True)
    add_module_list_fields(embed_focus, active_modules)
    deactivated = len(all_modules) - len(active_modules)
    if deactivated > 0:
        embed_focus.set_footer(text=f"{deactivated} deaktivierte Module ausgeblendet")
    await interaction.response.send_message(embed=embed_focus)


@bot.tree.command(
    name="kategorie",
    description=locale_str("Zeigt Module einer Kategorie mit ECTS-Übersicht", key="cmd.kategorie"),
)
@app_commands.describe(kategorie=locale_str("Name oder Kürzel der Kategorie", key="opt.kategorie"))
@app_commands.autocomplete(kategorie=category_autocomplete)
async def kategorie_command(interaction: discord.Interaction, kategorie: str):
    repo_obj = get_repo()
    category = repo_obj.get_category(kategorie)
    if category is None:
        available = ", ".join(str(item.get("name", "")) for item in repo_obj.categories)
        await interaction.response.send_message(
            f"Kategorie nicht gefunden. Verfügbar: {truncate(available, 1500)}",
            ephemeral=True,
        )
        return
    total_ects, active_modules, all_modules = ost_data.category_stats(repo_obj, category)
    embed_category = discord.Embed(
        title=f"Kategorie: {category.get('name', '')}",
        color=discord.Color.purple(),
    )
    required = category.get("required_ects")
    if required is not None:
        embed_category.add_field(
            name="ECTS",
            value=f"{total_ects} / {required} ECTS (aktiv)",
            inline=True,
        )
    else:
        embed_category.add_field(name="ECTS (aktiv)", value=str(total_ects), inline=True)
    embed_category.add_field(name="Module", value=str(len(active_modules)), inline=True)
    add_module_list_fields(embed_category, active_modules)
    deactivated = len(all_modules) - len(active_modules)
    if deactivated > 0:
        embed_category.set_footer(text=f"{deactivated} deaktivierte Module ausgeblendet")
    await interaction.response.send_message(embed=embed_category)


@bot.tree.command(
    name="semesterplan",
    description=locale_str("Erstellt einen Semesterplan-Vorschlag", key="cmd.semesterplan"),
)
@app_commands.describe(
    start=locale_str("Start-Semester: HS oder FS (Standard: aktuelles Semester)", key="opt.start"),
    fokus=locale_str("Optionaler Schwerpunkt", key="opt.fokus_opt"),
    semester=locale_str("Anzahl Semester", key="opt.semester"),
    ects=locale_str("Maximale ECTS pro Semester", key="opt.ects"),
)
@app_commands.autocomplete(fokus=focus_autocomplete)
async def semesterplan_command(
    interaction: discord.Interaction,
    start: Optional[str] = None,
    fokus: Optional[str] = None,
    semester: app_commands.Range[int, 1, 8] = 4,
    ects: app_commands.Range[int, 10, 40] = 30,
):
    repo_obj = get_repo()
    try:
        plan = ost_data.build_semester_plan(
            repo_obj,
            start_term=start,
            semester_count=int(semester),
            focus=fokus if fokus else None,
            ects_per_semester=int(ects),
        )
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
        return

    title_term = "HS" if plan["start_term"] == "HS" else "FS"
    embed_plan = discord.Embed(
        title=f"Semesterplan ab {title_term}",
        description="Vorschlag auf Basis von Voraussetzungen, Semesterangaben und ECTS-Limit. Keine offizielle Empfehlung.",
        color=discord.Color.purple(),
    )
    if plan["focus"] is not None:
        embed_plan.add_field(name="Schwerpunkt", value=truncate(str(plan["focus"].get("name", "")), 1024), inline=True)
    embed_plan.add_field(name="Module gesamt", value=str(plan["candidate_count"]), inline=True)
    embed_plan.add_field(name="Geplante ECTS", value=str(plan["total_planned_ects"]), inline=True)

    for semester_info in plan["semesters"]:
        lines = []
        for module in semester_info["modules"]:
            line = f"• {module_link(module)} — {int(module.get('ects') or 0)} ECTS"
            if module.get("isMandatory"):
                line += " (Pflicht)"
            lines.append(line)
        value = truncate("\n".join(lines), 1024) if lines else "Keine Module"
        embed_plan.add_field(
            name=f"Semester {semester_info['semester']} – {term_label(semester_info['term'], short=True)} ({semester_info['ects']} ECTS)",
            value=value,
            inline=False,
        )

    if plan["leftover"]:
        ids = ", ".join(str(module.get("id", "")) for module in plan["leftover"][:25])
        if len(plan["leftover"]) > 25:
            ids += f" (+{len(plan['leftover']) - 25} weitere)"
        embed_plan.add_field(
            name=f"Nicht eingeplant ({len(plan['leftover'])})",
            value=truncate(ids, 1024),
            inline=False,
        )
    await interaction.response.send_message(embed=embed_plan)


quote_group = app_commands.Group(name="quote", description="Prof-Zitate verwalten")


@quote_group.command(name="add", description=locale_str("Fügt ein Prof-Zitat hinzu", key="cmd.quote.add"))
@app_commands.describe(
    quote=locale_str("Der Zitattext", key="opt.quote"),
    professor=locale_str("Name des Professors", key="opt.professor"),
    course=locale_str("Zugehöriger Kurs (optional)", key="opt.course"),
    date=locale_str("Datum, an dem es gesagt wurde (optional)", key="opt.date"),
)
async def quote_add(
    interaction: discord.Interaction,
    quote: str,
    professor: str,
    course: Optional[str] = None,
    date: Optional[str] = None,
):
    await interaction.response.defer(ephemeral=True)
    try:
        saved = ost_data.add_quote(quote, professor, course, date, author_id=interaction.user.id)
    except (ValueError, OSError) as exc:
        await interaction.followup.send(f"Zitat konnte nicht gespeichert werden: {exc}", ephemeral=True)
        return

    sent = False
    channel_error = False
    if QUOTE_CHANNEL_ID:
        channel = bot.get_channel(QUOTE_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(QUOTE_CHANNEL_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
                channel_error = True
        if channel is not None:
            try:
                await channel.send(embed=build_quote_embed(saved))
                sent = True
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Failed to send quote to channel %s", QUOTE_CHANNEL_ID)
                channel_error = True
    if sent:
        message = "Zitat gespeichert und in den Zitat-Kanal gesendet."
    elif channel_error:
        message = "Zitat gespeichert, aber der Zitat-Kanal konnte nicht erreicht werden."
    else:
        message = "Zitat gespeichert (kein Zitat-Kanal konfiguriert)."
    await interaction.followup.send(message, ephemeral=True)


@quote_group.command(name="random", description=locale_str("Zeigt ein zufälliges Prof-Zitat", key="cmd.quote.random"))
async def quote_random(interaction: discord.Interaction):
    entry = ost_data.random_quote(ost_data.load_quotes())
    if entry is None:
        await interaction.response.send_message("Noch keine Zitate gespeichert.", ephemeral=True)
        return
    await interaction.response.send_message(embed=build_quote_embed(entry))


@quote_group.command(name="list", description=locale_str("Listet aktuelle Prof-Zitate", key="cmd.quote.list"))
@app_commands.describe(anzahl=locale_str("Anzahl der Zitate", key="opt.anzahl"))
async def quote_list(interaction: discord.Interaction, anzahl: app_commands.Range[int, 1, 25] = 10):
    quotes = ost_data.load_quotes()
    if not quotes:
        await interaction.response.send_message("Noch keine Zitate gespeichert.", ephemeral=True)
        return
    subset = quotes[-int(anzahl) :][::-1]
    embed_quotes = discord.Embed(
        title=f"Zitate ({len(quotes)} gespeichert)",
        color=discord.Color.purple(),
    )
    for offset, entry in enumerate(subset):
        global_index = len(quotes) - offset
        name = str(entry.get("professor", "?"))
        if entry.get("course"):
            name += f" • {entry['course']}"
        value = f"\"{entry.get('quote', '')}\""
        if entry.get("date"):
            value += f" — {entry['date']}"
        embed_quotes.add_field(
            name=truncate(f"#{global_index} {name}", 256),
            value=truncate(value, 1024),
            inline=False,
        )
    await interaction.response.send_message(embed=embed_quotes)


bot.tree.add_command(quote_group)

reminder_group = app_commands.Group(name="reminder", description="Erinnerungen verwalten")


@reminder_group.command(name="add", description=locale_str("Erstellt eine Erinnerung", key="cmd.reminder.add"))
@app_commands.describe(
    when=locale_str("Datum/Uhrzeit, z.B. 2026-12-24 18:00 oder 24.12.2026 18:00", key="opt.when"),
    text=locale_str("Erinnerungstext", key="opt.text"),
)
async def reminder_add(interaction: discord.Interaction, when: str, text: str):
    try:
        due = ost_data.parse_datetime_input(when)
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
        return
    if due <= datetime.now(timezone.utc):
        await interaction.response.send_message("Der Zeitpunkt liegt in der Vergangenheit.", ephemeral=True)
        return
    if interaction.channel_id is None:
        await interaction.response.send_message("Kein Zielkanal verfügbar.", ephemeral=True)
        return
    try:
        entry = ost_data.add_reminder(
            interaction.user.id,
            interaction.channel_id,
            text,
            due,
            guild_id=interaction.guild_id,
        )
    except (ValueError, OSError) as exc:
        await interaction.response.send_message(f"Erinnerung konnte nicht gespeichert werden: {exc}", ephemeral=True)
        return
    local_time = ost_data.format_datetime_local(entry["due"])
    await interaction.response.send_message(
        f"Erinnerung #{entry['id']} gesetzt für {local_time} (Ortszeit).",
        ephemeral=True,
    )


@reminder_group.command(name="list", description=locale_str("Listet deine Erinnerungen", key="cmd.reminder.list"))
async def reminder_list(interaction: discord.Interaction):
    reminders = ost_data.list_reminders_for_user(interaction.user.id)
    if not reminders:
        await interaction.response.send_message("Du hast keine Erinnerungen.", ephemeral=True)
        return
    embed_reminders = discord.Embed(
        title="Deine Erinnerungen",
        color=discord.Color.purple(),
    )
    for entry in reminders[:20]:
        local_time = ost_data.format_datetime_local(entry.get("due", ""))
        embed_reminders.add_field(
            name=truncate(f"#{entry.get('id')} – {local_time}", 256),
            value=truncate(str(entry.get("text", "")), 1024),
            inline=False,
        )
    if len(reminders) > 20:
        embed_reminders.set_footer(text=f"… und {len(reminders) - 20} weitere")
    await interaction.response.send_message(embed=embed_reminders, ephemeral=True)


@reminder_group.command(name="delete", description=locale_str("Löscht eine deiner Erinnerungen", key="cmd.reminder.delete"))
@app_commands.describe(reminder_id=locale_str("Erinnerungs-ID", key="opt.reminder_id"))
async def reminder_delete(interaction: discord.Interaction, reminder_id: int):
    removed = ost_data.delete_reminder(reminder_id, user_id=interaction.user.id)
    if not removed:
        await interaction.response.send_message("Erinnerung nicht gefunden.", ephemeral=True)
        return
    await interaction.response.send_message(f"Erinnerung #{reminder_id} gelöscht.", ephemeral=True)


bot.tree.add_command(reminder_group)


async def deliver_reminder(reminder: dict) -> bool:
    content = f"<@{reminder.get('user_id')}> Erinnerung: {reminder.get('text', '')}"
    channel_id = reminder.get("channel_id")
    if channel_id:
        try:
            channel = bot.get_channel(int(channel_id))
        except (TypeError, ValueError):
            channel = None
        if channel is None:
            try:
                channel = await bot.fetch_channel(int(channel_id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if channel is not None:
            try:
                await channel.send(content)
                return True
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Could not send reminder %s to channel", reminder.get("id"))
    try:
        user = await bot.fetch_user(int(reminder.get("user_id")))
        await user.send(content)
        return True
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, TypeError, ValueError):
        logger.exception("Could not deliver reminder %s", reminder.get("id"))
        return False


@tasks.loop(seconds=30)
async def reminder_loop():
    try:
        now = datetime.now(timezone.utc)
        due, _ = ost_data.split_due_reminders(ost_data.load_reminders(), now)
        if not due:
            return
        for reminder in due:
            await deliver_reminder(reminder)
        delivered_ids = {int(reminder.get("id")) for reminder in due if reminder.get("id") is not None}
        fresh = ost_data.load_reminders()
        kept = [reminder for reminder in fresh if int(reminder.get("id", -1)) not in delivered_ids]
        if len(kept) != len(fresh):
            ost_data.save_reminders(kept)
    except Exception:
        logger.exception("Reminder loop failed")


@reminder_loop.before_loop
async def before_reminder_loop():
    await bot.wait_until_ready()


async def refresh_data() -> bool:
    global repo, last_refresh, last_refresh_error
    if refresh_lock.locked():
        return False
    async with refresh_lock:
        try:
            await asyncio.to_thread(crawler.refresh_all)
            new_repo = await asyncio.to_thread(ost_data.load_repository)
            repo = new_repo
            last_refresh = datetime.now(timezone.utc)
            last_refresh_error = None
            logger.info("Refreshed module data: %d modules", len(new_repo.modules))
            return True
        except Exception as exc:
            last_refresh_error = str(exc)
            logger.exception("Data refresh failed")
            return False


@tasks.loop(hours=REFRESH_INTERVAL_HOURS if REFRESH_INTERVAL_HOURS > 0 else 24)
async def refresh_data_loop():
    await refresh_data()


@refresh_data_loop.before_loop
async def before_refresh_data_loop():
    await bot.wait_until_ready()


def storage_bytes() -> int:
    total = 0
    for directory in (ost_data.BASE_DIR / "data", ost_data.BASE_DIR / "data21", ost_data.BASE_DIR / "data23"):
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if path.is_file() and path.suffix in (".gz", ".json"):
                total += path.stat().st_size
    return total


def format_uptime(delta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {seconds}s"


@bot.tree.command(name="health", description=locale_str("Bot-Status und Dateninfo", key="cmd.health"))
async def health_command(interaction: discord.Interaction):
    repo_obj = get_repo()
    active_modules = sum(1 for module in repo_obj.modules if not module.get("isDeactivated"))
    quotes_count = len(ost_data.load_quotes())
    reminders_count = len(ost_data.load_reminders())
    embed_health = discord.Embed(title="OST Bot Status", color=discord.Color.green())
    embed_health.add_field(name="Status", value="Online", inline=True)
    embed_health.add_field(name="Latenz", value=f"{bot.latency * 1000:.0f} ms", inline=True)
    embed_health.add_field(name="Uptime", value=format_uptime(datetime.now(timezone.utc) - STARTED_AT), inline=True)
    embed_health.add_field(name="Module", value=f"{active_modules} aktiv / {len(repo_obj.modules)} gesamt", inline=True)
    embed_health.add_field(name="Studienordnung", value=f"data{repo_obj.study_order}", inline=True)
    embed_health.add_field(name="Speicher", value=f"{storage_bytes() / 1024:.1f} KB", inline=True)
    embed_health.add_field(name="Kategorien / Schwerpunkte", value=f"{len(repo_obj.categories)} / {len(repo_obj.focuses)}", inline=True)
    embed_health.add_field(name="Zitate / Erinnerungen", value=f"{quotes_count} / {reminders_count}", inline=True)
    if last_refresh is not None:
        embed_health.add_field(name="Letzter Daten-Refresh", value=ost_data.format_datetime_local(last_refresh), inline=False)
    else:
        refresh_text = "Aktiv" if REFRESH_INTERVAL_HOURS > 0 else "Deaktiviert"
        embed_health.add_field(name="Automatischer Refresh", value=refresh_text, inline=False)
    if last_refresh_error:
        embed_health.add_field(name="Letzter Refresh-Fehler", value=truncate(last_refresh_error, 1024), inline=False)
    await interaction.response.send_message(embed=embed_health, ephemeral=True)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    logger.error("App command error", exc_info=error)
    message = "Bei der Ausführung ist ein Fehler aufgetreten. Bitte versuche es später erneut."
    if isinstance(error, app_commands.CommandOnCooldown):
        message = f"Bitte warte {error.retry_after:.0f} Sekunden, bevor du den Befehl erneut nutzt."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except (discord.HTTPException, discord.InteractionResponded):
        logger.exception("Failed to send command error response")


ready_announced = False


@bot.event
async def on_ready():
    global ready_announced
    if ready_announced:
        return
    ready_announced = True
    logger.info("%s has connected to Discord!", bot.user)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN fehlt in .env")
    bot.run(DISCORD_TOKEN)
