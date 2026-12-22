#!/usr/bin/env python3
"""Render and check a local overview from its v1 JSON document and figures."""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import os
import re
import stat
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

import overview
import overview_json

TEMPLATE = overview.ASSETS / "template.html"
SECTION_IDS = overview.FULL_IDS[2:-1]
VERDICT_TONES = {"violated": "bad", "at-risk": "warn", "unverified": "muted", "holds": "ok"}
RISK_TONES = {"high": "bad", "medium": "warn", "low": "muted"}
CHECK_TONES = {"pass": "ok", "fail": "bad", "partial": "warn", "no-result": "muted", "none": "muted"}
EFFECT_TONES = {"holds": "ok", "weaker": "warn", "off": "bad", "changes": "accent", "unknown": "warn"}
STATUS_COUNT_ORDER = ("new", "changed", "weakened", "removed", "kept")

LABELS = {
    "en": {
        "contents": "Contents",
        "kicker": dict(zip(SECTION_IDS, (
            "Why", "What changes", "Rules", "Settings", "Changes", "Evidence", "Risks", "Undo", "Before merge",
        ))),
        "heading": dict(zip(SECTION_IDS, (
            "Why this change?", "What changes for people?", "Which rules must always hold?",
            "Which settings change these rules?", "What exactly was modified?", "How do we know it works?",
            "What can go wrong?", "How do we undo it?", "What to do before merging?",
        ))),
        "fact": {"role": "Role", "rules": "Rules", "risk": "Risk", "checked": "Checked"},
        "role": {
            "feature": "New feature", "fix": "Fix", "part-of-fix": "Part of a fix", "enabler": "Enabler",
            "follow-up": "Follow-up or cleanup", "maintenance": "Unrelated maintenance",
            "not-established": "Not established",
        },
        "verdict": {"violated": "Violated", "at-risk": "At risk", "unverified": "Unverified", "holds": "Holds"},
        "verdict_count": {"violated": "violated", "at-risk": "at risk", "unverified": "unverified", "holds": "hold"},
        "status": {
            "new": "New", "changed": "Changed", "weakened": "Weakened", "removed": "Removed",
            "kept": "Unchanged · code touched",
        },
        "status_count": {
            "new": "new", "changed": "changed", "weakened": "weakened", "removed": "removed", "kept": "unchanged",
        },
        "pre_existing": "Already broken before this change",
        "rule_fact": {"evidence": "Evidence", "before": "Before", "guard": "Guarded by", "depends": "Depends on"},
        "locations": "Code locations",
        "effect": {"holds": "holds", "weaker": "weaker", "off": "off", "changes": "changes", "unknown": "unknown"},
        "setting": "Setting",
        "default": "default",
        "cmp": ("Situation", "Before", "After"),
        "files_details": "Files and code locations",
        "file_cols": ("Path", "Status", "+", "−"),
        "all_files": "All changed files ({n})",
        "area_cols": ("Area", "Files", "+", "−"),
        "total": "Total",
        "excluded": "Review artifacts left out: {n}",
        "area": {"code": "Code", "tests": "Tests", "docs": "Docs", "config": "Config"},
        "other_locations": "Other code locations",
        "side": {"old": "before", "new": "after"},
        "location": {
            "implementation": "implementation", "test": "test", "config": "config", "docs": "docs", "caller": "caller",
        },
        "evidence_cols": ("Check", "What it proves", "Result"),
        "check_status": {"pass": "Pass", "fail": "Fail", "partial": "Partial", "no-result": "No result"},
        "check_count": {"pass": "passed", "fail": "failed", "partial": "partial", "no-result": "without a result"},
        "qa": "QA",
        "qa_proves": "Scenarios from the QA report",
        "qa_status": {
            "pass": "QA passed", "fail": "QA failed", "partial": "QA partial", "no-result": "QA without a result",
            "none": "No QA",
        },
        "qa_none_result": "No QA report.",
        "qa_result": "{passed} passed, {failed} failed, {noResult} without a result",
        "not_checked": "Not checked: ",
        "tests": "Tests ({n})",
        "level": {"high": "High", "medium": "Medium", "low": "Low", "none": "None"},
        "what_to_do": "What to do: ",
        "risks_note": "Risks listed: {n}",
        "no_checks": "No checks",
        "none": "none",
        "count": "{n} {label}",
        "answers": {
            "rules": "Rules touched: {n} ({counts}).",
            "policies": "Setting values listed: {n}. Each row shows the effect on the rules.",
            "changes": "Behaviors changed: {c}. Files changed: {f}.",
            "risks": "Highest risk: {level}. Risks listed: {n}.",
            "undo": "Steps to undo: {n}.",
            "before_merge": "Actions before merging: {n}.",
        },
        "rules_none": "No rule is touched.",
        "policies_none": "No setting changes these rules.",
        "risks_none": "No risk is listed.",
        "before_merge_none": "Nothing needs to be done before merging.",
        "callout_bad": "Violated rules: {items}{more} (section {section}).",
        "more": " and {n} more",
        "callout_local": "This overview describes uncommitted local changes ({n} paths). Commit them before merging.",
        "sources": {
            "plans": "Plans", "review": "Review report", "qa_plan": "QA plan", "qa_report": "QA report",
            "commits": "Commits", "more": "and more", "generated": "Generated from",
        },
    },
    "pl": {
        "contents": "Spis treści",
        "kicker": dict(zip(SECTION_IDS, (
            "Dlaczego", "Co się zmienia", "Reguły", "Ustawienia", "Zmiany", "Dowody", "Ryzyka", "Wycofanie", "Przed scaleniem",
        ))),
        "heading": dict(zip(SECTION_IDS, (
            "Dlaczego ta zmiana?", "Co zmienia się dla ludzi?", "Jakie reguły muszą zawsze obowiązywać?",
            "Które ustawienia zmieniają te reguły?", "Co dokładnie zmieniono?", "Skąd wiemy, że to działa?",
            "Co może pójść nie tak?", "Jak wycofać zmianę?", "Co zrobić przed scaleniem?",
        ))),
        "fact": {"role": "Rola", "rules": "Reguły", "risk": "Ryzyko", "checked": "Sprawdzono"},
        "role": {
            "feature": "Nowa funkcja", "fix": "Poprawka", "part-of-fix": "Część poprawki", "enabler": "Przygotowanie",
            "follow-up": "Uzupełnienie lub porządki", "maintenance": "Niezwiązana konserwacja",
            "not-established": "Nie ustalono",
        },
        "verdict": {"violated": "Naruszona", "at-risk": "Zagrożona", "unverified": "Bez wyniku", "holds": "Obowiązuje"},
        "verdict_count": {"violated": "naruszone", "at-risk": "zagrożone", "unverified": "bez wyniku", "holds": "obowiązują"},
        "status": {
            "new": "Nowa", "changed": "Zmieniona", "weakened": "Osłabiona", "removed": "Usunięta",
            "kept": "Bez zmian · kod zmieniony",
        },
        "status_count": {
            "new": "nowe", "changed": "zmienione", "weakened": "osłabione", "removed": "usunięte", "kept": "bez zmian",
        },
        "pre_existing": "Naruszona już przed tą zmianą",
        "rule_fact": {"evidence": "Dowód", "before": "Wcześniej", "guard": "Pilnuje", "depends": "Zależy od"},
        "locations": "Miejsca w kodzie",
        "effect": {"holds": "obowiązuje", "weaker": "słabsza", "off": "wyłączona", "changes": "zmienia się", "unknown": "nieznany"},
        "setting": "Ustawienie",
        "default": "domyślnie",
        "cmp": ("Sytuacja", "Przed", "Po"),
        "files_details": "Pliki i miejsca w kodzie",
        "file_cols": ("Ścieżka", "Status", "+", "−"),
        "all_files": "Wszystkie zmienione pliki ({n})",
        "area_cols": ("Obszar", "Pliki", "+", "−"),
        "total": "Razem",
        "excluded": "Pominięte artefakty przeglądu: {n}",
        "area": {"code": "Kod", "tests": "Testy", "docs": "Dokumentacja", "config": "Konfiguracja"},
        "other_locations": "Inne miejsca w kodzie",
        "side": {"old": "przed", "new": "po"},
        "location": {
            "implementation": "implementacja", "test": "test", "config": "konfiguracja", "docs": "dokumentacja",
            "caller": "wywołanie",
        },
        "evidence_cols": ("Kontrola", "Co potwierdza", "Wynik"),
        "check_status": {"pass": "Zaliczona", "fail": "Niezaliczona", "partial": "Częściowo", "no-result": "Brak wyniku"},
        "check_count": {"pass": "zaliczone", "fail": "niezaliczone", "partial": "częściowo", "no-result": "bez wyniku"},
        "qa": "QA",
        "qa_proves": "Scenariusze z raportu QA",
        "qa_status": {
            "pass": "QA zaliczone", "fail": "QA niezaliczone", "partial": "QA częściowo", "no-result": "QA bez wyniku",
            "none": "Brak QA",
        },
        "qa_none_result": "Brak raportu QA.",
        "qa_result": "zaliczone: {passed}, niezaliczone: {failed}, bez wyniku: {noResult}",
        "not_checked": "Nie sprawdzono: ",
        "tests": "Testy ({n})",
        "level": {"high": "Wysokie", "medium": "Średnie", "low": "Niskie", "none": "Brak"},
        "what_to_do": "Co zrobić: ",
        "risks_note": "Ryzyka: {n}",
        "no_checks": "Brak kontroli",
        "none": "brak",
        "count": "{label}: {n}",
        "answers": {
            "rules": "Reguły, których dotyczy zmiana: {n} ({counts}).",
            "policies": "Wartości ustawień: {n}. Każdy wiersz pokazuje wpływ na reguły.",
            "changes": "Zmienione zachowania: {c}. Zmienione pliki: {f}.",
            "risks": "Najwyższe ryzyko: {level}. Liczba ryzyk: {n}.",
            "undo": "Kroki wycofania: {n}.",
            "before_merge": "Działania przed scaleniem: {n}.",
        },
        "rules_none": "Zmiana nie dotyczy żadnej reguły.",
        "policies_none": "Żadne ustawienie nie zmienia tych reguł.",
        "risks_none": "Nie wskazano ryzyk.",
        "before_merge_none": "Przed scaleniem nie trzeba nic robić.",
        "callout_bad": "Naruszone reguły: {items}{more} (sekcja {section}).",
        "more": " i jeszcze {n}",
        "callout_local": "Ten opis dotyczy niezatwierdzonych zmian lokalnych (ścieżki: {n}). Zatwierdź je przed scaleniem.",
        "sources": {
            "plans": "Plany", "review": "Raport przeglądu", "qa_plan": "Plan QA", "qa_report": "Raport QA",
            "commits": "Commity", "more": "i więcej", "generated": "Wygenerowano z",
        },
    },
}


def labels_for(language: str) -> tuple[dict, bool]:
    primary = language.partition("-")[0]
    return LABELS.get(primary, LABELS["en"]), primary not in LABELS


def esc_literal(text: str) -> str:
    return html.escape(text, quote=True).replace("{", "&#123;").replace("\r", "&#13;")


def esc(text: str) -> str:
    return esc_literal(overview.normalize(text))


def code(text: str) -> str:
    style = ' style="white-space: pre-wrap"' if text != overview.normalize(text) else ""
    return f"<code{style}>{esc_literal(text)}</code>"


MD_PUNCTUATION = re.compile(r"[\\`*_\[\]{}#|~>]|@(?=[\w-])")
MD_LIST_START = re.compile(r"^(\d+)([.)])")
MD_AUTOLINK = re.compile(r"(https?|ftp)(?=://)|(www)(?=\.)", re.I)
# Markdown block boundaries must never come from the contents of a literal.
MD_LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


def md_text(text: str, *, literal: bool = False) -> str:
    if not literal:
        text = overview.normalize(text)
    # GitHub resolves mentions after decoding character entities and backslash escapes.
    escaped = MD_PUNCTUATION.sub(
        lambda match: "`@`" if match[0] == "@" else "\\" + match[0],
        text.replace("&", "&amp;").replace("<", "&lt;"),
    )
    escaped = MD_AUTOLINK.sub(r"\g<0>\\", escaped)
    if literal:
        escaped = MD_LINE_BREAK.sub(lambda match: f"&#{ord(match[0])};", escaped)
    if escaped.startswith(("-", "+", "=")):
        return "\\" + escaped
    return MD_LIST_START.sub(r"\1\\\2", escaped, count=1)


def code_span(text: str) -> str:
    if MD_LINE_BREAK.search(text):
        # Markdown normalizes newlines inside code spans, so keep them as text entities between spans.
        parts = []
        start = 0
        for match in MD_LINE_BREAK.finditer(text):
            if match.start() > start:
                parts.append(code_span(text[start:match.start()]))
            parts.append(f"&#{ord(match[0])};")
            start = match.end()
        if start < len(text):
            parts.append(code_span(text[start:]))
        return "".join(parts)

    width = max((len(run[0]) for run in re.finditer(r"`+", text)), default=0) + 1
    fence = "`" * width
    pad = " " if text.startswith("`") or text.endswith("`") or (
        text.startswith(" ") and text.endswith(" ") and text.strip(" ")
    ) else ""
    return fence + pad + text + pad + fence


def qa_status(qa: dict) -> str:
    if qa["report"] is None:
        return "none"
    if qa["failed"]:
        return "fail"
    if not qa["total"]:
        return "no-result"
    return "partial" if qa["noResult"] else "pass"


def verdict_counts(document: dict) -> Counter[str]:
    return Counter(rule["verdict"] for rule in document["rules"])


def id_list(item: dict, key: str) -> str:
    return ", ".join(item.get(key, ()))


def parenthesized(text: str) -> str:
    return f" ({text})" if text else ""


def render_pr(document: dict) -> str:
    """Render the PR section in English, with verification labels and results quoted verbatim."""
    labels = LABELS["en"]
    translation = document.get("pullRequest")
    role = labels["role"][document["summary"]["role"]]
    lead = translation["summary"] if translation else document["summary"]["lead"]
    summary = f"**Role:** {role}\n\n{md_text(lead)}"

    rules = document["rules"]
    if rules:
        translated_rules = {item["ruleId"]: item for item in translation["rules"]} if translation else {}
        counts = verdict_counts(document)
        verdicts = " · ".join(f"{counts[key]} {labels['verdict_count'][key]}" for key in overview.RULE_VERDICTS)
        rule_lines = [f"**{verdicts}**", ""]
        for rule in rules:
            prose = translated_rules.get(rule["id"], rule)
            text, evidence, guard = (md_text(overview.normalize(prose[field]).removesuffix("."))
                                     for field in ("text", "evidence", "guard"))
            status = "Unchanged" if rule["status"] == "kept" else labels["status"][rule["status"]]
            verdict = labels["verdict"][rule["verdict"]]
            origin = " (already broken before this change)" if (
                rule["verdict"] == "violated" and rule["origin"] == "pre-existing"
            ) else ""
            findings = parenthesized(id_list(rule, "findingIds"))
            rule_lines.append(f"- **{verdict} · {status}:** {text}{origin} — {evidence}{findings}; "
                              f"guarded by {guard}; settings: {md_text(prose['depends'])}")
        rule_section = "\n".join(rule_lines)
    else:
        rule_section = md_text((translation or document)["rulesNone"])

    translated_risks = {item["riskId"]: item for item in translation["risks"]} if translation else {}
    risk_lines = []
    for risk in document["risks"]:
        prose = translated_risks.get(risk["id"], risk)
        level = labels["level"][risk["level"]]
        linked = parenthesized(id_list(risk, "ruleIds"))
        risk_lines.append(f"- **{level}:** {md_text(prose['title'])}{linked} — {md_text(prose['action'])}")
    risk_section = "\n".join(risk_lines) or labels["risks_none"]

    verification = document["verification"]
    qa = verification["qa"]
    status = qa_status(qa)
    qa_result = ("no QA report (no result)" if status == "none"
                 else f"{labels['qa_result'].format(**qa)} ({status.replace('-', ' ')})")
    check_lines = [f"- QA → {qa_result}"]
    for check in verification["checks"]:
        result = md_text(check["result"], literal=True)
        check_lines.append(f"- {code_span(check['check'])} → {result} ({check['status'].replace('-', ' ')})")
    if "notChecked" in verification:
        note = (translation or verification)["notChecked"]
        check_lines.append(f"- Not checked: {md_text(note)}")

    steps = translation["rollback"] if translation else document["rollback"]["steps"]
    rollback = "\n".join(f"{index}. {md_text(step)}" for index, step in enumerate(steps, 1))
    sections = (summary, rule_section, risk_section, "\n".join(check_lines), rollback)
    return "\n\n".join(f"## {heading}\n{body}" for heading, body in zip(overview.PR_HEADINGS, sections)) + "\n"


@dataclass(frozen=True)
class RenderContext:
    files: list[overview.ChangedFile]
    excluded: int
    figures: dict[str, str]
    json_name: str
    json_sha256: str
    labels: dict


def compile_terms(terms: Iterable[dict]) -> list[tuple[re.Pattern[str], str]]:
    compiled = []
    for term in terms:
        forms = {term["term"], *term.get("forms", ())}
        forms.update(overview.normalize(form) for form in tuple(forms))
        alternatives = "|".join(re.escape(form) for form in sorted(forms - {""}, key=lambda form: (-len(form), form)))
        if alternatives:
            # Look ahead so a later valid occurrence is visible even if an earlier match overlaps another term.
            compiled.append((re.compile(rf"(?<!\w)(?=({alternatives})(?!\w))"), esc(term["definition"])))
    return compiled


class SectionProse:
    def __init__(self, terms: list[tuple[re.Pattern[str], str]]) -> None:
        self.terms = terms
        self.seen: set[int] = set()

    def __call__(self, text: str, *, literal: bool = False) -> str:
        normalized = overview.normalize(text)
        preserve_space = literal and text != normalized
        if not literal:
            text = normalized
        if len(self.seen) == len(self.terms):
            escaped = esc_literal(text)
            return f'<span style="white-space: pre-wrap">{escaped}</span>' if preserve_space else escaped
        matches = sorted((match.start(1), -match.end(1), index)
                         for index, (pattern, _) in enumerate(self.terms) if index not in self.seen
                         for match in pattern.finditer(text))
        parts = []
        cursor = 0
        for start, negative_end, index in matches:
            if start < cursor or index in self.seen:
                continue
            end = -negative_end
            parts.append(esc_literal(text[cursor:start]))
            parts.append(f'<span class="term" tabindex="0">{esc_literal(text[start:end])}'
                         f'<span class="def" role="tooltip">{self.terms[index][1]}</span></span>')
            self.seen.add(index)
            cursor = end
        parts.append(esc_literal(text[cursor:]))
        markup = "".join(parts)
        if preserve_space:
            return f'<span style="white-space: pre-wrap">{markup}</span>'
        return markup


def chip(tone: str, label: str) -> str:
    return f'<span class="chip {tone}">{esc(label)}</span>'


def table_head(columns: Iterable[str]) -> str:
    cells = "".join(f"<th>{esc(column)}</th>" for column in columns)
    return f"<thead><tr>{cells}</tr></thead>"


def table_row(values: Iterable[str]) -> str:
    return "<tr>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>"


def table(kind: str, columns: Iterable[str], rows: Iterable[str], footer: str = "") -> str:
    return f'<table class="{kind}">{table_head(columns)}<tbody>{"".join(rows)}</tbody>{footer}</table>'


def details(summary: str, markup: str) -> str:
    return f"<details><summary>{esc(summary)}</summary>{markup}</details>"


def html_list(items: Iterable[str], tag: str = "ul", kind: str = "") -> str:
    attributes = f' class="{kind}"' if kind else ""
    return f'<{tag}{attributes}>' + "".join(f"<li>{item}</li>" for item in items) + f"</{tag}>"


def location_ref(location: dict) -> str:
    start, end = location["start"], location["end"]
    suffix = f":{start}–{end}" if start != end else f":{start}"
    return code(location["path"] + suffix)


class OverviewHTMLRenderer:
    def __init__(self, document: dict, context: RenderContext) -> None:
        self.document = document
        self.context = context
        self.labels = context.labels
        self.full = document["mode"] == "full"
        ids = SECTION_IDS if self.full else SECTION_IDS[2:-1]
        self.numbers = dict(zip(ids, range(1, len(ids) + 1)))
        self.terms = compile_terms(document.get("terms", ()))
        self.verdicts = verdict_counts(document)
        self.qa_status = qa_status(document["verification"]["qa"])

    def count(self, group: str, key: str, count: int) -> str:
        return self.labels["count"].format(n=count, label=self.labels[group][key])

    def counts(self, counters: Counter[str], group: str, order: Iterable[str]) -> str:
        return " · ".join(self.count(group, key, counters[key]) for key in order if counters[key])

    def fact(self, label: str, value: str, note: str, dot: str | None = None) -> str:
        marker = f'<span class="dot {dot}" aria-hidden="true"></span> ' if dot else ""
        return (f'<div class="fact"><span class="fact-label">{esc(self.labels["fact"][label])}</span>'
                f'<span class="fact-value">{marker}{esc(value)}</span>'
                f'<span class="fact-note">{esc(note)}</span></div>')

    def summary(self) -> str:
        document, labels = self.document, self.labels
        summary, revision = document["summary"], document["revision"]
        prose = SectionProse(self.terms)
        lead = prose(summary["lead"])
        task = chip("muted", document["task"]) if document["task"] else ""
        branch = esc_literal(revision["branch"]) + " · " if "branch" in revision else ""
        day = document["date"]
        revision_label = f"{branch}{revision['head'][:7]} → {revision['base'][:7]}"
        statuses = Counter(check["status"] for check in document["verification"]["checks"])
        if self.qa_status == "fail" or statuses["fail"]:
            checked_dot = "bad"
        elif self.qa_status == "pass" and sum(statuses.values()) == statuses["pass"]:
            checked_dot = "ok"
        else:
            checked_dot = "warn"
        verdict_dot = "bad" if self.verdicts["violated"] else "warn" if self.verdicts["at-risk"] else None
        risk_tone = RISK_TONES.get(summary["risk"])
        rule_statuses = Counter(rule["status"] for rule in document["rules"])
        facts = "".join((
            self.fact("role", labels["role"][summary["role"]], summary.get("roleNote", "")),
            self.fact("rules", self.counts(self.verdicts, "verdict_count", overview.RULE_VERDICTS) or labels["none"],
                      self.counts(rule_statuses, "status_count", STATUS_COUNT_ORDER), verdict_dot),
            self.fact("risk", labels["level"][summary["risk"]], labels["risks_note"].format(n=len(document["risks"])),
                      risk_tone if risk_tone != "muted" else None),
            self.fact("checked", labels["qa_status"][self.qa_status],
                      self.counts(statuses, "check_count", labels["check_count"]) or labels["no_checks"], checked_dot),
        ))
        callouts = ""
        if self.verdicts["violated"]:
            violated = [rule for rule in document["rules"] if rule["verdict"] == "violated"]
            items = "; ".join(f'{rule["id"]}: {rule["text"]}' for rule in violated[:3])
            more = labels["more"].format(n=len(violated) - 3) if len(violated) > 3 else ""
            text = prose(labels["callout_bad"].format(items=items, more=more, section=self.numbers["rules"]))
            callouts = f'<p class="callout bad">{text}</p>'
        if revision["state"] == "local":
            warning = prose(labels["callout_local"].format(n=len(revision["uncommitted"])))
            callouts += f'<p class="callout warn">{warning}</p>'
        return (f'<header id="summary"><div class="kicker">{task}<span>{revision_label}</span>'
                f'<time datetime="{day}">{day}</time></div><h1>{esc(document["title"])}</h1>'
                f'<p class="lead">{lead}</p><div class="facts">{facts}</div>{callouts}</header>')

    def figure(self, figure: dict) -> str:
        identifier, kind = figure["id"], figure["kind"]
        css_class = "shot" if kind == "screenshot" else kind
        alt = "" if kind == "screenshot" else f' aria-label="{esc(figure["alt"])}"'
        return (f'<figure class="{css_class}" id="{identifier}"{alt}>{self.context.figures[identifier]}'
                f'<figcaption>{esc(figure["caption"])}</figcaption></figure>')

    def what(self, prose: SectionProse) -> str:
        figures = "".join(self.figure(figure) for figure in self.document.get("figures", ()) if figure["section"] == "what")
        rows = (f'<tr><td>{prose(row["situation"])}</td><td>{prose(row["before"])}</td>'
                f'<td class="after">{prose(row["after"])}</td></tr>' for row in self.document["beforeAfter"])
        return figures + table("cmp", self.labels["cmp"], rows)

    def locations(self, locations: Iterable[dict]) -> str:
        return html_list(
            f'{location_ref(item)} {self.labels["side"][item["side"]]} · '
            f'{self.labels["location"][item["role"]]} — {esc(item["label"])}' for item in locations
        )

    def rules(self, prose: SectionProse) -> str:
        labels = self.labels
        rules = self.document["rules"]
        if not rules:
            return f'<p class="none">{prose(self.document["rulesNone"])}</p>'
        badges = "".join(chip(VERDICT_TONES[key], self.count("verdict_count", key, self.verdicts[key]))
                         for key in overview.RULE_VERDICTS if self.verdicts[key])
        cards = []
        for rule in rules:
            status, verdict, identifier = rule["status"], rule["verdict"], rule["id"]
            origin = rule["origin"] if verdict == "violated" else ""
            origin_attr = f' data-origin="{origin}"' if origin else ""
            heading = chip(VERDICT_TONES[verdict], labels["verdict"][verdict]) + chip("muted", labels["status"][status])
            if origin == "pre-existing":
                heading += chip("muted", labels["pre_existing"])
            text = prose(rule["text"])
            facts = []
            for key, label in labels["rule_fact"].items():
                if key not in rule:
                    continue
                value = prose(rule[key])
                attribute = ""
                if key == "evidence":
                    attribute = ' class="evidence"'
                    if (findings := id_list(rule, "findingIds")):
                        value += f" — {findings}"
                facts.append(f"<dt>{label}</dt><dd{attribute}>{value}</dd>")
            locations = details(labels["locations"], self.locations(rule["locations"])) if rule.get("locations") else ""
            cards.append(f'<article class="rule card" data-status="{status}" data-verdict="{verdict}"{origin_attr}>'
                         f'<div class="rule-head">{heading}<span class="rule-id">{identifier}</span></div>'
                         f'<p class="rule-text">{text}</p><dl class="rule-facts">{"".join(facts)}</dl>{locations}</article>')
        return f'<div class="verdicts">{badges}</div>' + "\n".join(cards)

    def policies(self, prose: SectionProse) -> str:
        labels = self.labels
        policies = self.document["policies"]
        if not policies:
            return f'<p class="none">{prose(self.document["policiesNone"])}</p>'
        referenced = {effect["ruleId"] for policy in policies for effect in policy["effects"]}
        columns = [rule for rule in self.document["rules"] if rule["id"] in referenced]
        headers = "".join(f'<th title="{esc(rule["text"])}">{rule["id"]}</th>' for rule in columns)
        rows = []
        notes = []
        for policy in policies:
            name = code(f'{policy["key"]} = {policy["value"]}')
            where = prose(policy["where"])
            default = f' · {labels["default"]}' if policy["isDefault"] else ""
            effects = {effect["ruleId"]: effect for effect in policy["effects"]}
            cells = []
            for rule in columns:
                effect = effects.get(rule["id"])
                if effect is None:
                    cells.append('<td><span class="na">—</span></td>')
                else:
                    value = effect["effect"]
                    cells.append(f'<td>{chip(EFFECT_TONES[value], labels["effect"][value])}</td>')
            rows.append(f'<tr><td class="setting">{name} <span class="where">{where}{default}</span></td>'
                        f'{"".join(cells)}</tr>')
            notes.extend((name, effect) for effect in policy["effects"] if "note" in effect)
        foot = html_list((f'{name} → {item["ruleId"]}: {prose(item["note"])}' for name, item in notes),
                         kind="notes") if notes else ""
        return (f'<table class="policy-matrix"><thead><tr><th>{labels["setting"]}</th>{headers}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table>{foot}')

    def topic(self, topic: dict) -> str:
        question = f' — {esc(topic["question"])}' if "question" in topic else ""
        rules = parenthesized(id_list(topic, "ruleIds"))
        return f'<p><strong>{esc(topic["title"])}</strong>{question}{rules}</p>{self.locations(topic["locations"])}'

    def all_files(self) -> str:
        labels = self.labels
        totals = overview.Totals()
        areas = {key: overview.Totals() for key in overview.AREAS}
        for file in self.context.files:
            totals.include(file)
            areas[file.area].include(file)
        rows = (table_row((labels["area"][key], str(area.files), str(area.added), str(area.deleted)))
                for key, area in areas.items() if area.files)
        total = table_row((labels["total"], str(totals.files), str(totals.added), str(totals.deleted)))
        stats = table("areas", labels["area_cols"], rows, f"<tfoot>{total}</tfoot>")
        return details(labels["all_files"].format(n=totals.files),
                       f'{stats}<p>{labels["excluded"].format(n=self.context.excluded)}</p>')

    def changes(self, prose: SectionProse) -> str:
        labels = self.labels
        changes = self.document["changes"]
        topics = {topic["id"]: topic for topic in self.document["topics"]}
        topic_sets = [set(change["topicIds"]) for change in changes]
        figures: dict[int | None, list[str]] = defaultdict(list)
        for figure in self.document.get("figures", ()):
            if figure["section"] == "changes":
                links = figure.get("topicIds", ())
                destination = next((i for i, ids in enumerate(topic_sets) if not ids.isdisjoint(links)), None)
                figures[destination].append(self.figure(figure))

        indices: dict[str, list[int]] = defaultdict(list)
        for i, file in enumerate(self.context.files):
            for path in file.paths():
                indices[path].append(i)
        cards = []
        for i, change in enumerate(changes):
            files = sorted({index for path in change["paths"] for index in indices.get(path, ())})
            rows = []
            for index in files:
                file = self.context.files[index]
                path = file.path if file.old_path is None else f"{file.old_path} → {file.path}"
                added, deleted = (str(value) if value is not None else "—" for value in (file.added, file.deleted))
                rows.append(table_row((code(path), file.status[0], added, deleted)))
            file_table = table("files", labels["file_cols"], rows)
            mapped = "".join(self.topic(topics[identifier]) for identifier in change["topicIds"])
            technical = details(labels["files_details"], file_table + mapped)
            cards.append(f'<article class="change card"><h3>{esc(change["title"])}</h3>'
                         f'<p>{prose(change["description"])}</p><p class="who">{prose(change["audience"])}</p>'
                         f'{"".join(figures[i])}{technical}</article>')
        used = set().union(*topic_sets)
        other = "".join(self.topic(topic) for identifier, topic in topics.items() if identifier not in used)
        remaining = details(labels["other_locations"], other) if other else ""
        return "".join(figures[None]) + "\n".join(cards) + remaining + self.all_files()

    def evidence(self, prose: SectionProse) -> str:
        labels, verification = self.labels, self.document["verification"]
        qa = verification["qa"]
        qa_chip = chip(CHECK_TONES[self.qa_status], labels["qa_status"][self.qa_status])
        report = qa["report"]
        result = labels["qa_none_result"] if report is None else f'{labels["qa_result"].format(**qa)} ({code(report)})'
        rows = [table_row((labels["qa"], labels["qa_proves"], f"{qa_chip} {result}"))]
        for check in verification["checks"]:
            check_name = prose(check["check"], literal=True)
            proves = prose(check["proves"]) + parenthesized(id_list(check, "ruleIds"))
            if (findings := id_list(check, "findingIds")):
                proves += f" — {findings}"
            status = check["status"]
            check_result = f'{chip(CHECK_TONES[status], labels["check_status"][status])} {prose(check["result"], literal=True)}'
            rows.append(table_row((check_name, proves, check_result)))
        not_checked = (f'<p>{labels["not_checked"]}{prose(verification["notChecked"])}</p>'
                       if "notChecked" in verification else "")
        tests = self.document.get("tests", ())
        if tests:
            items = (f'{code(test["name"])}{parenthesized(id_list(test, "ruleIds"))} — '
                     f'{", ".join(location_ref(item) for item in test["locations"])}' for test in tests)
            test_details = details(labels["tests"].format(n=len(tests)), html_list(items))
        else:
            test_details = ""
        return table("evidence", labels["evidence_cols"], rows) + not_checked + test_details

    def risks(self, prose: SectionProse) -> str:
        cards = []
        for risk in self.document["risks"]:
            level = risk["level"]
            badge = chip(RISK_TONES[level], self.labels["level"][level])
            cards.append(f'<article class="risk card">{badge}<p><strong>{esc(risk["title"])}</strong> — '
                         f'{prose(risk["description"])}{parenthesized(id_list(risk, "ruleIds"))}</p>'
                         f'<p class="action">{self.labels["what_to_do"]}{prose(risk["action"])}</p></article>')
        return "\n".join(cards)

    def answers(self) -> dict[str, str]:
        document, labels = self.document, self.labels
        answer = labels["answers"]
        n_rules, n_policies, n_risks = (len(document[key]) for key in ("rules", "policies", "risks"))
        rollback = document["rollback"]
        values = {
            "rules": answer["rules"].format(n=n_rules, counts=self.counts(
                self.verdicts, "verdict_count", overview.RULE_VERDICTS,
            )) if n_rules else labels["rules_none"],
            "policies": answer["policies"].format(n=n_policies) if n_policies else labels["policies_none"],
            "changes": answer["changes"].format(c=len(document["changes"]), f=len(self.context.files)),
            "evidence": document["verification"]["summary"],
            "risks": answer["risks"].format(level=labels["level"][document["summary"]["risk"]], n=n_risks)
            if n_risks else labels["risks_none"],
            "undo": rollback.get("summary") or answer["undo"].format(n=len(rollback["steps"])),
        }
        if self.full:
            goal, impact = (document["summary"][key] for key in ("goal", "impact"))
            actions = document["beforeMerge"]
            before_merge = answer["before_merge"].format(n=len(actions)) if actions else labels["before_merge_none"]
            values.update(why=goal, what=impact, **{"before-merge": before_merge})
        return values

    def sections(self) -> str:
        sections = []
        answers = self.answers()
        render = {"what": self.what, "rules": self.rules, "policies": self.policies, "changes": self.changes,
                  "evidence": self.evidence, "risks": self.risks}
        for key, number in self.numbers.items():
            prose = SectionProse(self.terms)
            answer = prose(answers[key]) if key in ("why", "what", "evidence", "undo") else esc(answers[key])
            if key in render:
                content = render[key](prose)
            elif key == "undo":
                content = html_list(map(prose, self.document["rollback"]["steps"]), "ol", "steps")
            elif key == "before-merge" and self.document["beforeMerge"]:
                content = html_list(map(prose, self.document["beforeMerge"]), kind="checklist")
            else:
                content = ""
            sections.append(f'<section id="{key}"><div class="section-kicker">{number} · {self.labels["kicker"][key]}</div>'
                            f'<h2>{self.labels["heading"][key]}</h2><p class="answer">{answer}</p>{content}</section>')
        return "\n".join(sections)

    def toc(self) -> str:
        title = self.labels["contents"]
        links = (f'<a href="#{key}"><span class="num">{number}</span>{self.labels["kicker"][key]}</a>'
                 for key, number in self.numbers.items())
        return f'<nav id="toc" aria-label="{title}"><div class="toc-title">{title}</div>{html_list(links, "ol")}</nav>'

    def sources(self) -> str:
        sources, labels = self.document["sources"], self.labels["sources"]
        values = {"plans": ", ".join(map(code, sources["plans"])),
                  "review": code(sources["review"]) if sources["review"] else ""}
        if "qaPlan" in sources:
            values["qa_plan"] = code(sources["qaPlan"]) if sources["qaPlan"] else ""
        values["qa_report"] = code(sources["qaReport"]) if sources["qaReport"] else ""
        commits = [f'{code(commit["sha"][:7])} {esc(commit["subject"])}' for commit in sources["commits"]]
        if sources.get("commitsTruncated"):
            commits.append(labels["more"])
        values["commits"] = "; ".join(commits)
        none = self.labels["none"]
        paragraphs = "".join(f"<p>{labels[key]}: {value or none}</p>" for key, value in values.items())
        return f'<footer id="sources">{paragraphs}<p>{labels["generated"]} {code(self.context.json_name)}</p></footer>'

    def body(self) -> str:
        layout = "layout with-toc" if self.full else "layout"
        toc = self.toc() if self.full else ""
        return (f'<main class="sheet">\n{self.summary()}\n<div class="{layout}">{toc}<div class="content">'
                f'\n{self.sections()}\n</div></div>\n{self.sources()}\n</main>')


def render_html(document: dict, context: RenderContext) -> str:
    """Render HTML without reading from Git or modifying the document."""
    template = TEMPLATE.read_text(encoding="utf-8")
    values = {"{{LANG}}": esc(document["language"]), "{{MODE}}": esc(document["mode"]),
              "{{JSON_SHA256}}": esc(context.json_sha256), "{{TITLE}}": esc(document["title"]), "{{BODY}}": ""}
    if any(template.count(key) != 1 for key in values):
        raise overview.OverviewError("template.html is damaged")
    values["{{BODY}}"] = OverviewHTMLRenderer(document, context).body()
    return overview.PLACEHOLDER.sub(lambda match: values.get(match[0], match[0]), template)


DOCUMENT_SUFFIX = "-overview.json"
FIGURE_ID = re.compile(r"F[1-9][0-9]*")
IMAGE_TYPES = {"png": "PNG", "jpg": "JPEG", "gif": "GIF", "webp": "WebP"}
MEMBER_SUFFIX = r"\.(?:svg|" + "|".join(IMAGE_TYPES) + ")"
MAX_SVG_BYTES = 1024 * 1024
SVG_NS = "{http://www.w3.org/2000/svg}"
# Only passive drawing primitives and local definitions are needed for flows and mockups.
SVG_TAGS = frozenset("""
    svg g defs title desc line rect circle ellipse polyline polygon path text tspan
    marker clipPath mask linearGradient radialGradient stop
""".split())
SVG_ATTRS = frozenset("""
    id class role aria-label aria-labelledby aria-describedby aria-hidden
    viewBox preserveAspectRatio width height x y dx dy x1 y1 x2 y2 cx cy r rx ry fx fy fr
    d points pathLength transform opacity fill fill-opacity fill-rule stroke stroke-width stroke-opacity
    stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin stroke-miterlimit color vector-effect
    font-family font-size font-weight font-style text-anchor textLength lengthAdjust dominant-baseline
    alignment-baseline rotate marker-start marker-mid marker-end markerWidth markerHeight markerUnits
    refX refY orient clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits
    gradientUnits gradientTransform spreadMethod offset stop-color stop-opacity
""".split())
SVG_LOCAL_REF_ATTRS = frozenset(("marker-start", "marker-mid", "marker-end", "clip-path", "mask"))
SVG_LOCAL_REF = re.compile(r"none|url\(#[A-Za-z_][\w.:-]*\)")


@dataclass(frozen=True)
class ArtifactSet:
    json: Path
    html: Path
    pr: Path
    assets: tuple[Path, ...]
    stem: str


@dataclass
class RenderResult:
    problems: list[str]
    warnings: list[str]
    document: dict | None
    secrets: dict[str, str]
    html: str | None = None
    pr: str | None = None


def display(repo: Path, path: Path) -> str:
    return Path(os.path.relpath(path, repo)).as_posix()


def file_mode(path: Path) -> int:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return 0


def artifact_set(repo: Path, json_path: Path, *, allocated_for: str | None) -> ArtifactSet:
    """Locate a set; before destructive operations, verify ownership of all its members."""
    path = repo / json_path
    if not path.name.endswith(DOCUMENT_SUFFIX):
        raise overview.OverviewError(f"the document name must end with {DOCUMENT_SUFFIX}")
    stem = path.name.removesuffix(DOCUMENT_SUFFIX)
    directory = path.parent
    if allocated_for is not None:
        directory = directory.resolve()
        if (directory != overview.output_directory(repo).resolve() or not overview.ARTIFACT_STEM.fullmatch(stem)
                or not stat.S_ISREG(file_mode(directory / path.name))):
            raise overview.OverviewError(f"{allocated_for} accepts only artifacts allocated by paths")
        path = directory / path.name

    html_path = directory / f"{stem}-overview.html"
    pr_path = directory / f"{stem}-pr.md"
    member = re.compile(re.escape(stem) + "-" + FIGURE_ID.pattern + MEMBER_SUFFIX)
    assets = tuple(sorted(entry for entry in directory.iterdir() if member.fullmatch(entry.name)))
    if allocated_for is not None:
        paths = (path, html_path, pr_path, *assets)
        for entry in paths:
            mode = file_mode(entry)
            if mode and not stat.S_ISREG(mode):
                raise overview.OverviewError(f"{display(repo, entry)} is not a regular git-ignored artifact")
        overview.require_ignored_artifacts(repo, (Path(display(repo, entry)) for entry in paths))

    return ArtifactSet(path, html_path, pr_path, assets, stem)


def read_bounded(path: Path, limit: int) -> bytes:
    mode = file_mode(path)
    if mode and not stat.S_ISREG(mode):
        raise overview.OverviewError("expected a regular overview document or figure")
    with path.open("rb") as stream:
        return stream.read(limit + 1)


def image_type(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def svg_problems(text: str, prefix: str, path: str) -> list[str]:
    syntax = f"{prefix}: {path} must contain exactly one <svg> element and nothing else"
    if not re.match(r"<svg[\s>]", text) or not text.endswith("</svg>"):
        return [syntax]
    # Embed the original XML in HTML only when both parsers agree on its markup.
    # Comments, CDATA and processing instructions have different parsing rules.
    if "<!" in text or "<?" in text:
        return [f"{prefix}: SVG must not contain comments, declarations or processing instructions"]
    if "{{" in text:
        return [f"{prefix}: SVG must not contain '{{{{'; this sequence is reserved for template placeholders"]
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return [syntax]
    if root.tag not in ("svg", SVG_NS + "svg"):
        return [syntax]
    for node in root.iter():
        tag = node.tag.removeprefix(SVG_NS)
        if tag in ("style", "foreignObject"):
            return [f"{prefix}: SVG must not contain <style> or <foreignObject>"]
        if tag not in SVG_TAGS:
            return [f"{prefix}: SVG contains a forbidden element"]
        if tag in ("title", "desc") and len(node):
            return [f"{prefix}: <{tag}> must contain only text"]
        for name, value in node.attrib.items():
            if name not in SVG_ATTRS or (name in SVG_LOCAL_REF_ATTRS and not SVG_LOCAL_REF.fullmatch(value)):
                return [f"{prefix}: SVG contains a forbidden attribute or attribute value"]
            if name == "id" and (value in overview.FULL_IDS or FIGURE_ID.fullmatch(value)):
                return [f"{prefix}: SVG contains a reserved id"]

    parsed = overview.parse_html(text)
    children = [child for child in parsed.children if isinstance(child, overview.Element)]
    if (len(children) != 1 or children[0].tag != "svg"
            or any(child.strip() for child in parsed.children if isinstance(child, str))):
        return [syntax]
    return list(overview.safety_problems(children[0], None, prefix, True))


def figure_markup(
    repo: Path, directory: Path, stem: str, assets: set[Path], figure: dict, problems: list[str],
) -> str | None:
    identifier = figure["id"]
    prefix = f"figure {identifier}"
    base = f"{stem}-{identifier}"
    if figure["kind"] != "screenshot":
        path = directory / f"{base}.svg"
        shown = display(repo, path)
        if path not in assets:
            problems.append(f"render {prefix}: missing {shown}")
            return None
        data = read_bounded(path, MAX_SVG_BYTES)
        try:
            text = data.decode("utf-8").strip() if len(data) <= MAX_SVG_BYTES else None
        except UnicodeDecodeError:
            text = None
        if text is None:
            problems.append(f"render {prefix}: {shown} must be UTF-8 text of at most {MAX_SVG_BYTES} bytes")
            return None
        issues = svg_problems(text, prefix, shown)
        if issues:
            problems.extend(f"render {issue}" for issue in issues)
            return None
        return text

    images = [path for ext in IMAGE_TYPES if (path := directory / f"{base}.{ext}") in assets]
    if not images:
        problems.append(f"render {prefix}: missing {base}.png, .jpg, .gif or .webp; run figure")
        return None
    if len(images) > 1:
        problems.append(f"render {prefix}: more than one screenshot; run figure")
        return None
    path = images[0]
    shown = display(repo, path)
    data = read_bounded(path, overview.MAX_FILE_BYTES)
    if len(data) > overview.MAX_FILE_BYTES:
        problems.append(f"render {prefix}: {shown} is larger than 5 MiB")
        return None
    kind = image_type(data)
    if kind is None or path.suffix != "." + kind[0]:
        problems.append(f"render {prefix}: {shown} is not a {IMAGE_TYPES[path.suffix[1:]]} image")
        return None
    encoded = base64.b64encode(data).decode("ascii")
    return f'<img src="data:{kind[1]};base64,{encoded}" alt="{esc(figure["alt"])}">'


def render_document(repo: Path, artifacts: ArtifactSet) -> RenderResult:
    """Validate the document and figures, then render from the validated diff snapshot."""
    data = read_bounded(artifacts.json, overview_json.MAX_DOCUMENT_BYTES)
    validation = overview_json.validate(data, repo, scan_artifacts=True)
    warnings, problems = [], []
    for issue in validation.issues:
        (warnings if issue.level == "warning" else problems).append(f"json {issue.describe()}")
    document = validation.document
    result = RenderResult(problems, warnings, document, validation.secrets)
    if problems:
        return result

    assert document is not None and validation.diff is not None
    language = document["language"]
    labels, fallback = labels_for(language)
    if fallback:
        warnings.append(f'render no labels for language "{language}"; the HTML uses English labels')
    if language.partition("-")[0] != "en" and "pullRequest" not in document:
        problems.append("render pullRequest is required when language is not English")

    rules = document["rules"]
    order = [(overview.RULE_VERDICTS.index(rule["verdict"]), overview.STATUS_ORDER.index(rule["status"]))
             for rule in rules]
    if order != sorted(order):
        problems.append("render rules must be sorted by verdict, then status")
    if any(rule["id"] != f"R{i}" for i, rule in enumerate(rules, 1)):
        problems.append("render rule IDs must be R1 to R<n> in order")

    figures = document.get("figures", ())
    in_what = [figure["id"] for figure in figures if figure["section"] == "what"]
    if document["mode"] == "short":
        problems.extend(f'render figure {identifier}: section "what" exists only in full mode' for identifier in in_what)
    if len(in_what) > 1:
        problems.append('render only one figure may use section "what"')
    if problems:
        return result

    assets = set(artifacts.assets)
    markup = {}
    for figure in figures:
        content = figure_markup(repo, artifacts.json.parent, artifacts.stem, assets, figure, problems)
        if content is not None:
            markup[figure["id"]] = content
    if not problems:
        context = RenderContext(validation.diff.files, validation.diff.excluded, markup, artifacts.json.name,
                                hashlib.sha256(data).hexdigest(), labels)
        result.html = render_html(document, context)
        result.pr = render_pr(document)
    return result


def import_figure(repo: Path, artifacts: ArtifactSet, identifier: str, source: str) -> int:
    if not FIGURE_ID.fullmatch(identifier):
        raise overview.OverviewError("figure ID must match F<n>")
    src = Path(source)
    if (reason := overview.input_error(repo, src)) is not None:
        raise overview.OverviewError(f"image {source} rejected: {reason}")
    data = read_bounded(repo / src, overview.MAX_FILE_BYTES)
    if len(data) > overview.MAX_FILE_BYTES:
        raise overview.OverviewError(f"image {source} is larger than 5 MiB")
    kind = image_type(data)
    if kind is None:
        raise overview.OverviewError(f"image {source} is not a PNG, JPEG, GIF or WebP image")
    base = f"{artifacts.stem}-{identifier}"
    directory = artifacts.json.parent
    destination = directory / f"{base}.{kind[0]}"
    shown = display(repo, destination)
    overview.require_ignored_artifacts(repo, (Path(shown),))

    # Do not disturb a previously copied image until its replacement is complete.
    with tempfile.NamedTemporaryFile(dir=directory, prefix=f".{base}-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            overview.require_ignored_artifacts(repo, (Path(display(repo, temporary)),))
            stream.write(data)
            stream.close()
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    for path in artifacts.assets:
        if path != destination and path.stem == base and path.suffix[1:] in IMAGE_TYPES:
            path.unlink()

    print(f"figure: {shown}")
    return 0


def print_diagnostics(result: RenderResult, *, checking: bool) -> None:
    messages = [("problem", result.problems), ("warning", result.warnings)]
    if not checking:
        messages.reverse()
    pattern = overview.secret_pattern(result.secrets)
    for label, entries in messages:
        for text in entries:
            line = f"{label}: {text}"
            print(pattern.sub(lambda match: overview.masked(match[0]), line) if pattern else line)


def render(repo: Path, artifacts: ArtifactSet) -> int:
    for path in (artifacts.html, artifacts.pr):
        path.unlink(missing_ok=True)
    result = render_document(repo, artifacts)
    print_diagnostics(result, checking=False)
    if result.problems:
        return 1

    assert result.html is not None and result.pr is not None
    artifacts.html.write_bytes(result.html.encode("utf-8"))
    artifacts.pr.write_bytes(result.pr.encode("utf-8"))
    print(f"rendered: {display(repo, artifacts.html)} {display(repo, artifacts.pr)}")
    return 0


def read_artifact(path: Path) -> bytes | None:
    mode = file_mode(path)
    if not mode:
        return None
    if not stat.S_ISREG(mode):
        raise overview.OverviewError("expected a regular overview artifact")
    return path.read_bytes()


def check(repo: Path, artifacts: ArtifactSet, *, final: bool) -> int:
    result = render_document(repo, artifacts)
    json_name = display(repo, artifacts.json)
    contents = {}
    for path, expected in ((artifacts.html, result.html), (artifacts.pr, result.pr)):
        data = read_artifact(path)
        shown = display(repo, path)
        if expected is not None:
            if data is None:
                result.problems.append(f"{shown} is missing; run render")
            elif data != expected.encode("utf-8"):
                result.problems.append(f"{shown} does not match a render of {json_name}; run render")
        if data is not None:
            contents[path] = data.decode("utf-8", errors="replace")

    if result.html is not None and artifacts.html in contents and artifacts.pr in contents:
        assert result.document is not None
        problems, warnings, actual = overview.artifact_problems(
            contents[artifacts.html], contents[artifacts.pr], result.document["mode"],
        )
        result.problems.extend(problems)
        result.warnings.extend(warnings)
        expected_counts = verdict_counts(result.document)
        if actual != expected_counts:
            json_counts = {key: expected_counts[key] for key in overview.RULE_VERDICTS}
            html_counts = {key: actual[key] for key in overview.RULE_VERDICTS}
            result.problems.append(f"JSON rule verdict counts differ from the HTML: JSON {json_counts}; HTML {html_counts}")

    scanned = [(display(repo, path), text) for path, text in contents.items()]
    for path in artifacts.assets:
        if path.suffix == ".svg" and (data := read_artifact(path)) is not None:
            scanned.append((display(repo, path), data.decode("utf-8", errors="replace")))
    result.problems.extend(overview.credential_problems(scanned, result.secrets))
    print_diagnostics(result, checking=True)
    if not result.problems:
        print("check: ok")
        return 0
    if final:
        deleted = []
        try:
            for path in (artifacts.json, artifacts.html, artifacts.pr, *artifacts.assets):
                if file_mode(path):
                    path.unlink()
                    deleted.append(display(repo, path))
        except OSError:
            print("error: could not delete rejected artifacts")
            return 2
        print("deleted: " + " ".join(deleted))
    return 1


def parse_args() -> argparse.Namespace:
    parser = overview.Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("figure", "render", "check"):
        subcommand = commands.add_parser(name)
        subcommand.add_argument("--repo", type=Path)
        if name == "check":
            subcommand.add_argument("--final", action="store_true")
        subcommand.add_argument("json", type=Path)
        if name == "figure":
            subcommand.add_argument("id")
            subcommand.add_argument("source")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        repo = overview.repo_root(args.repo)
        if args.command == "check":
            artifacts = artifact_set(repo, args.json, allocated_for="--final" if args.final else None)
            return check(repo, artifacts, final=args.final)
        artifacts = artifact_set(repo, args.json, allocated_for=args.command)
        if args.command == "figure":
            return import_figure(repo, artifacts, args.id, args.source)
        return render(repo, artifacts)
    except overview.OverviewError as error:
        print(f"error: {error}")
    except (OSError, ValueError, RecursionError):
        print("error: could not read or render overview artifacts")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
