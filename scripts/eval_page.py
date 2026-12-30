"""Polish evaluation report and plain-text summary over the same four cards."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from html import escape

from eval_assess import assess
from eval_contract import ARMS
from eval_metrics import duration
from eval_scope import history, overview, price
from eval_views import fmt

STYLE = """
*{box-sizing:border-box} body{margin:0;background:#f4f6fb;color:#14263c;font:16px/1.5 system-ui,sans-serif}
main{max-width:90rem;margin:auto;padding:clamp(8px,1.5vw,24px)} h1,h2,h3{line-height:1.2;overflow-wrap:anywhere}
h1{font-size:clamp(1.375rem,3vw,2rem);margin:0 0 .25rem} h2{margin-top:0} h3{font-size:1rem}
section,header,.card{background:white;border:1px solid #d5dfeb;border-radius:12px;padding:clamp(12px,2vw,28px);margin:1rem 0}
header{border-top:4px solid #126f6b;margin:0 0 .5rem;padding:8px 12px;font-size:.875rem;line-height:1.35}
header p{margin:.2rem 0 0} .identity{font:12px/1.35 monospace}
p,li{overflow-wrap:anywhere} .scroll{overflow:auto;max-height:32rem}
table{width:100%;border-spacing:0;font:14px/1.5 system-ui;font-variant-numeric:tabular-nums;text-align:left}
th,td{padding:9px 12px;border-bottom:1px solid #e1e8f0;vertical-align:top} th{background:#e8eef6;position:sticky;top:0;white-space:nowrap}
tr:nth-child(even){background:#f7f9fd} td{min-width:5rem;overflow-wrap:break-word} tr:hover{background:#effaf8}
a{color:#075b94} strong{color:#105c5b} summary{cursor:pointer;font-weight:600;margin:1rem 0}
.pass{color:#006750}.fail{color:#a62315}.incomplete{color:#805100}.hash{font:12px/1.4 monospace;min-width:14rem}
td strong,td a[href^="#s-"],header td{white-space:nowrap}
.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.75rem}
.card{margin:0;padding:16px;font-size:.9375rem;line-height:1.4}
.card h2{font-size:1.0625rem;margin:0}.answer{font-size:1.25rem;line-height:1.25;font-weight:700;color:#105c5b;margin:.375rem 0 0}
.card ul{margin:.375rem 0 0;padding-left:1rem}.card li+li{margin-top:.25rem}
@media(width>=700px){header{margin-bottom:.75rem;padding:12px 16px}}
@media(width<700px){
  .cards{grid-template-columns:minmax(0,1fr);gap:.375rem}
  .card{padding:8px;font-size:.8125rem;line-height:1.35}.card h2{font-size:.9375rem}
  .answer{font-size:1rem}.answer,.card ul{margin-top:.25rem}.card li+li{margin-top:.125rem}
  th,td{padding:8px}td{min-width:6rem}
}
"""

_TITLE = "Ewaluacja AV Harness"
_QUESTIONS = (
    "Czy jest OK?",
    "Czy jest lepiej niż w bazie OMP?",
    "Ile kosztuje i jak długo trwa ta praca?",
    "Co dalej?",
)
_STATUS = {"ok": "OK", "fix": "Do poprawy", "no_data": "Brak danych", "exempt": "Nie dotyczy"}
_QUALITY = {
    "better": "Lepiej", "same": "Bez istotnej zmiany", "worse": "Gorzej",
    "mixed": "Wynik mieszany", "not_comparable": "Nie da się porównać",
}
_WORK = {
    "review": ("Code Review", "za przegląd PR-a", "od zlecenia do raportu"),
    "decision": ("Pojedyncza rola", "za poprawną decyzję", "do decyzji na tym samym wejściu"),
    "plan": ("Planowanie", "za gotowy plan", "od zlecenia do gotowego planu, z rundami poprawek"),
    "plan_review": ("Plan Review", "za recenzję planu", "do werdyktu"),
    "card": ("Delivery", "za kartę, która przeszła niezależne testy", "od zlecenia do odbioru, z poprawkami"),
    "scenario": ("QA", "za poprawnie oceniony scenariusz, także prawidłowy FAIL", "do werdyktu z dowodem"),
    "diagnosis": ("Debug", "za potwierdzoną diagnozę", "do przyczyny popartej dowodem"),
    "control": ("Kontrola bez modelu", "za kontrolę", "do wyniku kontroli"),
    "unknown": ("Inna praca", "za jednostkę pracy", "od startu do wyniku"),
}
_REASONS = {
    "unplanned": "brak zamrożonego planu",
    "baseline": "brak pasującej, zatwierdzonej bazy OMP",
    "conditions": "warunki wykonania nie zgadzają się z planem",
    "evidence": "brakuje dowodu lub dowód się zmienił",
    "format": "zapis nie jest zgodny z kontraktem",
    "interrupted": "seria została zatrzymana",
    "unfinished": "seria nie jest kompletna",
    "missing_series": "brak wskazanej serii OMP",
    "no_omp": "brak serii OMP",
    "stale_sha": "seria sprawdzała inne SHA niż wskazane w zakresie",
    "not_comparable": "dane nie spełniają warunków porównania",
    "sample_too_small": "za mała próba (potrzeba co najmniej 2 par)",
    "missing_cost": "brak pomiaru kosztu",
    "missing_time": "brak pomiaru czasu",
    "missing_metric": "brak pomiaru metryki",
    "missing_observation": "brak obserwacji",
    "ambiguous_window": "niejednoznaczne okno rozliczenia",
    "no_successes": "brak sukcesów",
    "no_model": "bez kosztu modelu",
    "tariff_unknown": "brak wersji cennika",
    "tariff_mismatch": "różne wersje cennika",
    "more_unfinished": "badana wersja ma więcej nieukończonych prób",
    "zero_baseline": "baza równa zero; bez zmiany procentowej",
    "no_history": "brak wcześniejszych pomiarów",
    "no_comparable_runs": "brak porównywalnych prób",
    "other_metrics": "inny profil metryk lub wymagana metryka",
    "other_cases": "inne przypadki lub ich ustawienia",
    "other_conditions": "inne warunki wykonania",
    "insufficient_sample": "za mała próba",
    "unknown_outcome": "brak oceny wyniku",
    "no_units": "brak jednostek pracy",
    "no_findings": "brak potwierdzonych ustaleń",
    "zero_denominator": "zerowy mianownik",
    "stale_coverage": "wycena nie odzwierciedla wykonanych prób",
    "experiment_deviation": "odpowiedzi modeli odbiegają od profilu eksperymentu",
    "unresolved_coverage": "próby lub opłaty nie zostały rozliczone",
}
_BASELINE_GAPS = {
    "missing_baseline": ("brak zatwierdzonej bazy", "Zatwierdź bazę dla tej roli lub wskaż jej rejestr.", False),
    "superseded_baseline": (
        "ta baza już nie obowiązuje",
        "Porównaj z obowiązującą bazą dla tej roli, a jeśli jej nie ma, zatwierdź nową.", True,
    ),
    "grader_changed": (
        "zmienił się oceniający lub wersja testów",
        "Zatwierdź nową bazę dla tego oceniającego i wersji testów.", True,
    ),
    "metric_profile_changed": ("zmienił się profil metryk", "Użyj profilu metryk z bazy albo zatwierdź nową bazę.", True),
    "experiment_changed": (
        "zmienił się profil eksperymentu bazy", "Przywróć ustawienia eksperymentu z bazy.", True,
    ),
    "missing_experiment": ("w planie brakuje profili eksperymentu", "Zamroź plan z profilami obu wariantów.", True),
    "baseline_mismatch": ("warunki planu nie zgadzają się z bazą", "Zamroź plan na warunkach z bazy.", True),
    "cases_changed": (
        "zestaw przypadków lub powtórek nie zgadza się z bazą", "Użyj przypadków i powtórek z bazy.", True,
    ),
    "insufficient_data": (
        "za mało powtórek wobec zatwierdzonej bazy", "Uruchom brakujące powtórki z planu bazy.", True,
    ),
    "threshold_mismatch": ("reguły lub progi nie zgadzają się z bazą", "Użyj reguł i progów z zatwierdzonej bazy.", True),
}
_ARM = {"baseline": "baza", "candidate": "badana wersja"}
_SCOPE = {"required": "wymagana", "informational": "informacyjna", "calibration": "kalibracja"}
_BILLING = {"paid": "Zapłacone", "tariff": "Według cennika", "quota": "Limit", "forecast": "Prognoza"}
_CHARGE_SCOPES = {
    "work": "Praca", "setup": "Przygotowanie", "calibration": "Kalibracja", "judging": "Dodatkowi sędziowie",
}
_REQUIREMENTS = {"met": "spełnione", "unmet": "niespełnione", "unknown": "nie sprawdzono"}
_LIMITS = {"time_limit", "cost_limit", "attempt_limit", "limit_reached", "over_limit"}
_TERMINAL_STOPS = {"model_substituted", "billing_switched", "experiment_deviation"}

_Number = Decimal | int
_Card = tuple[str, str, list[str]]


def _decimal(value: _Number, places: int, *, signed: bool = False, trim: bool = False) -> str:
    rounded = Decimal(value).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    digits = f"{abs(rounded):,.{places}f}"
    if trim and places:
        digits = digits.rstrip("0").rstrip(".")
    sign = "−" if rounded < 0 else "+" if signed and rounded > 0 else ""
    return sign + digits.replace(",", "\u00a0").replace(".", ",")


def amount(value: _Number, unit: str = "USD", *, signed: bool = False) -> str:
    """Format money without rounding small nonzero amounts to cents."""
    places = 4 if 0 < abs(value) < Decimal("0.1") else 2
    return f"{_decimal(value, places, signed=signed)} {unit}"


def elapsed(value: _Number, *, signed: bool = False) -> str:
    """Round elapsed time before splitting it into displayed units."""
    absolute = abs(Decimal(value))
    tenths = absolute.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    sign = "−" if value < 0 and tenths else "+" if value > 0 and signed and tenths else ""
    if tenths < 60:
        return f"{sign}{_decimal(tenths, 1)} s"
    seconds = int(absolute.to_integral_value(rounding=ROUND_HALF_UP))
    if seconds < 3600:
        minutes, seconds = divmod(seconds, 60)
        return f"{sign}{minutes} min {seconds} s"
    minutes = int((absolute / 60).to_integral_value(rounding=ROUND_HALF_UP))
    hours, minutes = divmod(minutes, 60)
    return f"{sign}{_decimal(hours, 0)} h {minutes:02} min"


def _percent(value: _Number, *, signed: bool = False) -> str:
    return f"{_decimal(value, 1, signed=signed, trim=True)}%"


def _quantity(value: _Number, unit: str | None, *, signed: bool = False) -> str:
    if unit == "s":
        return elapsed(value, signed=signed)
    if unit == "USD":
        return amount(value, signed=signed)
    if unit == "fraction":
        return _percent(value * 100, signed=signed)
    digits = _decimal(value, 2, signed=signed, trim=True)
    return f"{digits} {unit}" if unit and unit != "count" else digits


def _delta(value: _Number, unit: str | None, *, signed: bool = True) -> str:
    if unit == "fraction":
        return f"{_decimal(value * 100, 1, signed=signed, trim=True)} pkt proc."
    return _quantity(value, unit, signed=signed)


def _reason(code: str | None) -> str:
    return _REASONS.get(code, code) if code is not None else "nie podano powodu"


def _upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def metric_value(metric: dict | None, unit: str | None) -> str:
    """Display a reported observation, including the sample behind a fraction."""
    if not metric or metric["value"] is None:
        return _reason(metric.get("reason")) if metric and metric.get("reason") else "brak pomiaru"
    value = _quantity(metric["value"], unit)
    if unit == "fraction" and metric.get("numerator") is not None:
        numerator = _decimal(metric["numerator"], 2, trim=True)
        denominator = _decimal(metric["denominator"], 2, trim=True)
        return f"{value} ({numerator}/{denominator})"
    return value


def _arm_value(row: dict, arm: str) -> str | None:
    measurement = row["values"].get(arm)
    if measurement is None:
        return None
    value = metric_value(measurement, row["unit"])
    if row["totals"].get(arm) is not None and measurement.get("reason") == "no_successes":
        value += f" (łącznie {_quantity(row['totals'][arm], row['unit'])})"
    if measurement["state"] == "partial":
        value += f" (pomiar {_decimal(measurement['n'], 0)} z {_decimal(measurement['expected'], 0)})"
    return value + " (niepełna seria)" if row["partial"].get(arm) else value


def _change(row: dict, *, percent: bool = False) -> str | None:
    if row["delta"] is None:
        return None
    change = _delta(row["delta"], row["unit"])
    if percent:
        if row["delta_pct"] is not None:
            change += ", " + _percent(row["delta_pct"], signed=True)
        elif row["pct_reason"]:
            change += ", " + _reason(row["pct_reason"])
    return change


def _values(row: dict, *, percent: bool = False, compare: bool = True) -> str:
    if any(arm not in ARMS for arm in row["values"]):
        return " · ".join(f"{_ARM.get(arm, arm)}: {_arm_value(row, arm)}" for arm in row["values"])
    before, after = (_arm_value(row, arm) for arm in ARMS)
    if before is None and after is None:
        return "brak pomiaru"
    if before is None or after is None:
        return f"baza: {before}" if after is None else f"badana wersja: {after}"
    text = f"{before} → {after}"
    return f"{text} ({change})" if compare and (change := _change(row, percent=percent)) else text


def _work_labels(item: dict) -> tuple[str, str, str]:
    kind = item["kind"]
    name, cost, time = _WORK[kind]
    if kind == "decision" and item["subject"]["type"] == "configuration":
        name = "Pojedyncza decyzja"
    elif kind == "unknown" and item["work_unit"]:
        name += f" ({item['work_unit']})"
    return name, f"Koszt {cost}", f"Czas {time}"


def _subject(item: dict, *, versions: bool = False) -> str:
    subject = item["subject"]
    kind = subject["type"]
    if kind == "configuration":
        return "Cała konfiguracja ról"
    label = {"role": "Rola", "plugin": "Wtyczka", "series": "Seria", "harness": "Wersja"}[kind]
    label += f" {subject['name']}"
    if versions and subject["before"] is not None:
        label += f": {subject['before']} → {subject['after']}"
    return label


def _unit_label(unit: dict) -> str:
    if unit["kind"] == "pull_request":
        return f"PR #{unit['number']}: {unit['title']}"
    return f"Seria {unit['series_id']}"


def _candidate(item: dict) -> str:
    if item["candidate_id"] is None:
        return ""
    return f" · {item['candidate_id']} · {item['candidate_sha'][:12]}"


def _sample(item: dict) -> str:
    sample = item["sample"]
    return f"Przypadki: {_decimal(sample['cases'], 0)} · Pary: {_decimal(sample['pairs'], 0)}"


def _status(status: str, preliminary: bool) -> str:
    return _STATUS[status] + (" · Tylko test wstępny" if preliminary else "")


def _decision_reason(item: dict) -> str:
    if item["control_failures"]:
        return "Nieudane kontrole: " + ", ".join(item["control_failures"])
    if rule := item["failed_rule"]:
        return (
            f"Niespełniona reguła {rule['metric']}: {_values(rule)}; "
            f"dozwolone pogorszenie: {_delta(rule['threshold'], rule['unit'], signed=False)}"
        )
    if gap := item["gap"]:
        code, group = gap["code"], gap["group"]
        if group == "baseline" and item["control"]:
            reason = "brak pasującego, zatwierdzonego profilu Claude Code"
        else:
            reason = _gap_reason(gap)
        return f"{_upper_first(reason)} ({code})"
    return "Reguły wymagane przez plan są spełnione."


def _regressions(item: dict) -> str:
    return "Pogorszone przypadki: " + ", ".join(item["regressions"])


def _gap_reason(gap: dict) -> str:
    code = gap["code"]
    if gap["group"] == "baseline" and gap["field"] == "execution.baseline":
        return "brakuje pomiarów wariantu bazowego"
    if gap["group"] == "baseline" and code in _BASELINE_GAPS:
        return _BASELINE_GAPS[code][0]
    return _reason(code if code == "experiment_deviation" else gap["group"])


def _baseline_approval(item: dict) -> str:
    baseline = item["baseline"]
    if baseline is None:
        return ""
    date = datetime.fromisoformat(baseline["approved_at"]).date().isoformat()
    return f"baza {baseline['baseline_id']} zatwierdzona {date}"


def _has_unfinished_threshold(item: dict) -> bool:
    return any(row["metric"] == "unfinished_rate" and row["threshold"] is not None
               for row in item["quality"]["metrics"])


def _quality_rows(item: dict) -> tuple[str, str, str]:
    date = item["date"]
    if date:
        try:
            date = datetime.fromisoformat(date).date().isoformat()
        except (TypeError, ValueError):
            # An incomplete execution can retain a malformed timestamp.
            pass
    when = f" · {date}" if date else ""
    baseline = _baseline_approval(item) or fmt(item["baseline_id"])
    header = f"{baseline} → {fmt(item['candidate_id'])}{when} · {_sample(item)}"
    rows = item["quality"]["metrics"]
    if item["blocker"]:
        gap = item["gap"]
        reason = _gap_reason(gap) if gap and item["blocker"] == "not_comparable" else _reason(item["blocker"])
        quality = _upper_first(reason) + "."
    elif rows:
        priority = {"worse": 0, "better": 1, "same": 2, "unassessed": 3}
        rule = item["failed_rule"]
        chosen = rule if rule and rule["category"] == "quality" else min(rows, key=lambda row: (
            priority.get(row["status"], 4), row["scope"] != "required"
        ))
        quality = f"{chosen['metric']}: {_values(chosen)}"
        if chosen["threshold"] is None:
            quality += " · bez progu A/A, nie oceniamy"
    else:
        quality = "Brak pomiaru jakości."
    notes = []
    if item["regressions"]:
        notes.append(_regressions(item))
    reliability = item["reliability"]
    if reliability["worse"]:
        before, after = (reliability["arms"][arm]["unfinished"] for arm in ARMS)
        note = f"nieukończone próby {_decimal(before, 0)} → {_decimal(after, 0)}"
        if not _has_unfinished_threshold(item):
            note += ", bez ustalonego progu"
        notes.append(note)
    return header, quality, " · ".join(notes)


def _efficiency_status(row: dict, kind: str) -> tuple[str, int]:
    category = "koszt" if kind == "cost" else "czas"
    better, worse = ("taniej", "drożej") if kind == "cost" else ("szybciej", "wolniej")
    state = row["status"]
    if state == "better":
        return better, 1
    if state == "worse":
        return worse, -1
    if state == "unassessed":
        if row["delta"] < 0:
            return f"{better} (bez progu)", 1
        if row["delta"] > 0:
            return f"{worse} (bez progu)", -1
        return f"{category}: bez różnicy w pomiarze", 0
    return ({
        "same": f"{category} bez istotnej zmiany",
        "not_comparable": f"{category}u nie porównujemy",
        "missing": f"brak pomiaru {category}u",
        "no_successes": "brak sukcesów",
        "not_applicable": "bez kosztu modelu",
        "not_faster": "czasu nie liczymy jako przyspieszenia",
    }[state], 0)


def _cost_values(row: dict, *, compare: bool = True) -> str:
    if row["status"] == "not_applicable":
        return _reason("no_model")
    return _values(row, percent=True, compare=compare)


def _work_values(item: dict, *, compare: bool = True) -> tuple[str, str]:
    _, cost, time = _work_labels(item)
    return (
        f"{cost}: {_cost_values(item['cost'], compare=compare)}",
        f"{time}: {_values(item['time'], percent=True, compare=compare)}",
    )


def _efficiency(item: dict, *, stale: bool = False) -> tuple[str, list[str]]:
    if stale:
        return "Kosztu nie porównujemy; czasu nie porównujemy", [
            *_work_values(item, compare=False), _upper_first(_reason("stale_sha")) + ".",
        ]
    cost, time = item["cost"], item["time"]
    arms = cost["values"].keys() | time["values"].keys()
    if not arms:
        return "Brak pomiaru kosztu; brak pomiaru czasu", []
    lines = list(_work_values(item))
    if len(arms) == 1:
        return "Pomiary jednej wersji", lines
    first, cost_direction = _efficiency_status(cost, "cost")
    second, time_direction = _efficiency_status(time, "time")
    connector = {1: " i ", -1: ", ale ", 0: "; "}[cost_direction * time_direction]
    stated = {"no_model", "no_successes"} if cost["status"] == "no_successes" else {"no_model"}
    reasons = dict.fromkeys(row["reason"] for row in (cost, time) if row["reason"] and row["reason"] not in stated)
    if reasons:
        lines.append("; ".join(_reason(reason) for reason in reasons))
    return _upper_first(first) + connector + second, lines


def _money(api: _Number, plan: _Number) -> str:
    return f"{amount(api)} z API i {amount(plan)} abonamentu według cennika"


def _forecast(pricing: dict) -> str:
    if prediction := pricing["forecast"]:
        if prediction["state"] == "estimated":
            return (
                f"oczekiwany czas: {elapsed(prediction['expected_s'])} "
                f"({elapsed(prediction['low_s'])}–{elapsed(prediction['high_s'])})"
            )
        why = _reason(prediction["reason"])
    else:
        why = _price_reason(pricing) or "brak danych do prognozy"
    return f"brak oszacowania czasu: {why}"


def _price_reason(pricing: dict) -> str | None:
    if pricing["state"] == "missing":
        return "brak wyceny"
    if pricing["state"] == "mismatch":
        return "brak wyceny: plik dotyczy innego planu"
    if pricing["reason"]:
        return _reason(pricing["reason"])
    return None


def _estimate(pricing: dict) -> str:
    if why := _price_reason(pricing):
        return f"koszt nieznany: {why}" if pricing["reason"] else why
    remaining = pricing["to_finish"]
    return "do " + _money(remaining["api_usd"], remaining["plan_usd"]) if remaining is not None else "koszt nieznany"


@dataclass(frozen=True)
class _Series:
    entry: dict
    item: dict
    anchor: str


@dataclass(frozen=True)
class _Page:
    scope: dict | None
    overview: dict
    omp: dict[str, _Series]
    controls: list[_Series]
    prices: dict[str, dict]

    def series_price(self, sid: str | None) -> dict:
        return self.prices[sid] if sid in self.prices else price(None, None)


def _status_card(
    page: _Page, focus: _Series | None, lead: dict | None, units: list[dict],
) -> tuple[str, list[str]]:
    view = page.overview
    answer = _status(view["status"], view["preliminary"])
    lines = []
    if page.scope and (package := page.scope["package"]):
        version = _candidate(focus.item) if focus and len(units) == 1 else ""
        lines.append(f"Paczka {package['name']} {package['version']}{version}")
    elif lead and lead["kind"] == "pull_request":
        lines.append(_unit_label(lead) + (_candidate(focus.item) if focus else f" · {lead['candidate_sha'][:12]}"))
    elif len(units) == 1 and focus:
        lines.append(_subject(focus.item, versions=True) + _candidate(focus.item))
    elif page.scope and lead and focus:
        lines.append(_unit_label(lead) + _candidate(focus.item))
    if len(units) > 1:
        if view["blockers"]:
            lines.append("Blokują: " + "; ".join(_unit_label(unit) for unit in view["blockers"]))
        counts = Counter(unit["status"] for unit in units)
        lines.append(" · ".join(f"{label} {_decimal(counts[key], 0)}" for key, label in _STATUS.items()))
    elif lead and lead["reason"]:
        lines.append(_upper_first(_reason(lead["reason"])) + ".")
        if focus:
            lines.append(_sample(focus.item))
    elif focus:
        lines.extend((_decision_reason(focus.item), _sample(focus.item)))
    else:
        lines.append("Brak serii OMP w tym zakresie.")
    return answer, lines


def _quality_card(page: _Page, focus: _Series | None, blocker: dict | None) -> tuple[str, list[str]]:
    many = len(page.omp) > 1
    status = page.overview["quality"] if focus or many else "not_comparable"
    lines = []
    if many:
        counts = page.overview["quality_counts"]
        lines.append(" · ".join(f"{label} {_decimal(counts[key], 0)}" for key, label in _QUALITY.items() if counts[key]))
    if blocker and blocker["reason"]:
        if not many:
            status = "not_comparable"
        lines.append(f"{_unit_label(blocker)} · {_reason(blocker['reason'])}.")
        if focus:
            lines.append(_quality_rows(focus.item)[0])
    elif focus:
        header, quality, notes = _quality_rows(focus.item)
        if many:
            header = f"Seria {focus.item['series_id']} · {header}"
        lines.extend((header, f"{quality} · {notes}" if many and notes else quality))
        if notes and not many:
            lines.append(notes)
    else:
        lines.append("Brak serii OMP do porównania.")
    return _QUALITY[status], lines


def _cost_total(vectors: list[dict | None]) -> str:
    known = [vector for vector in vectors if vector is not None]
    if len(known) < len(vectors):
        return f"brak pełnych danych: {_decimal(len(known), 0)} z {_decimal(len(vectors), 0)} serii"
    return _money(sum(vector["api_usd"] for vector in known), sum(vector["plan_usd"] for vector in known))


def _package_cost(page: _Page, scope: dict) -> tuple[str, list[str]]:
    spent = _cost_total([page.series_price(sid)["spent"] for sid in page.omp])
    check_time = duration(scope["started_at"], scope["reported_at"])
    time = elapsed(check_time) if check_time is not None else "brak pomiaru czasu"
    controls = {series.item["series_id"] for series in page.controls}
    target_ids = dict.fromkeys((
        *page.omp,
        *(sid for unit in page.overview["units"] for sid in unit["series"] if sid not in controls),
    ))
    prices = [page.series_price(sid) for sid in target_ids]
    waiting = [pricing["to_finish"] for pricing in prices]
    unassigned = sum(unit["reason"] == "no_omp" and not any(
        sid not in controls for sid in unit["series"]
    ) for unit in page.overview["units"])
    remaining = _cost_total(waiting + [None] * unassigned)
    if all(vector is not None for vector in waiting) and not unassigned:
        remaining = "do " + remaining
    forecast = (
        "Prognozy czasu osobno w tabeli Zakres."
        if any(pricing["state"] != "missing" for pricing in prices)
        else "Brak oszacowania czasu: brak wycen."
    )
    return "Koszt i czas sprawdzenia paczki", [
        f"Nowy koszt sprawdzenia: {spent}",
        f"Czas od rozpoczęcia sprawdzania do raportu: {time}",
        f"Koszt brakujących prób: {remaining} · {forecast}",
    ]


def _efficiency_card(page: _Page, focus: _Series | None) -> tuple[str, list[str]]:
    if not page.omp:
        return "Brak pomiaru kosztu; brak pomiaru czasu", []
    if page.scope and page.scope["package"]:
        return _package_cost(page, page.scope)
    stale = page.overview["stale_series"]
    if len(page.omp) == 1:
        if focus is None:
            return "Brak pomiaru kosztu; brak pomiaru czasu", []
        return _efficiency(focus.item, stale=focus.item["series_id"] in stale)
    lines = []
    for key, up, down in (("cost", "taniej", "drożej"), ("time", "szybciej", "wolniej")):
        counts = Counter(
            "not_comparable" if sid in stale else series.item[key]["status"]
            for sid, series in page.omp.items()
        )
        groups = [(up, counts["better"]), (down, counts["worse"]), ("bez istotnej zmiany", counts["same"])]
        for state, label in (("unassessed", "bez progu"), ("not_faster", "nie liczymy jako przyspieszenia")):
            if counts[state]:
                groups.append((label, counts[state]))
        groups.append(("bez porównania", len(page.omp) - sum(count for _, count in groups)))
        lines.append(" · ".join(f"{label} {_decimal(count, 0)}" for label, count in groups))
    label = (
        "Osobno dla każdej roli"
        if all(series.item["subject"]["type"] == "role" for series in page.omp.values())
        else "Osobno dla każdej serii"
    )
    return label, lines


def _unfinished_action(series: _Series) -> tuple[str, bool]:
    stop = series.entry["execution"].get("stop_reason")
    codes = {issue["code"] for issue in series.entry["reasons"]}
    if stop in _TERMINAL_STOPS or _TERMINAL_STOPS.intersection(codes):
        return "Zacznij nową serię na warunkach z planu; tej próby nie można ponowić w tej serii.", True

    if stop == "time_limit" or "time_limit" in codes:
        return "Zacznij nową serię; w tej serii nie da się przedłużyć limitu czasu.", True
    if _LIMITS.intersection(codes) or stop in _LIMITS:
        return "Sprawdź wyczerpany limit. Przed kolejną próbą uzyskaj ważną zgodę na dalsze uruchomienia.", True
    if (stop and stop not in ("incomplete", "interrupted")) or "after_stop" in codes:
        return "Usuń przyczynę zatrzymania i sprawdź zgodę przed wznowieniem serii.", False
    if missing := series.item["sample"]["missing"]:
        return f"Dokończ serię: brakuje {_decimal(missing, 0)} prób.", True
    if "missing_metric" in codes:
        return "Uzupełnij brakujący pomiar metryki i zbuduj raport ponownie.", False
    if {"missing_time", "missing_cost", "ambiguous_window"} & codes:
        return "Uzupełnij lub wyjaśnij brakujące pomiary kosztu i czasu.", False
    return "Sprawdź przyczynę niekompletnej serii przed wznowieniem.", False


def _series_action(series: _Series) -> tuple[str, bool] | None:
    item = series.item
    if item["status"] != "ok":
        stop = series.entry["execution"].get("stop_reason")
        if (stop and stop not in ("incomplete", "interrupted")) or any(
            issue["code"] in _LIMITS
            or issue["code"] in _TERMINAL_STOPS
            or issue["code"] == "after_stop"
            for issue in series.entry["reasons"]
        ):
            return _unfinished_action(series)
    if item["status"] == "fix":
        if item["control_failures"]:
            return "Usuń przyczynę nieudanych kontroli i powtórz je na tych samych wejściach.", True
        action = {
            "harness": "Sprawdź zgodność z nową wersją OMP",
            "configuration": "Popraw konfigurację ról jako całość",
        }.get(item["subject"]["type"], "Popraw wskazaną rolę lub wtyczkę")
        if item["regressions"]:
            action += f", sprawdź pogorszone przypadki ({', '.join(item['regressions'])})"
        return action + " i powtórz serię na tych samych wejściach.", True
    if item["status"] == "no_data" and (gap := item["gap"]):
        group = gap["group"]
        if group in ("interrupted", "unfinished"):
            return _unfinished_action(series)
        if group == "baseline":
            if gap["field"] == "execution.baseline" and item["baseline"] is not None:
                return "Uruchom brakujące powtórki wariantu bazowego.", True
            if gap["field"] not in ("execution.baseline", "profile") and gap["code"] in _BASELINE_GAPS:
                _, action, requires_run = _BASELINE_GAPS[gap["code"]]
                return action, requires_run
        return {
            "unplanned": ("Zamroź plan i uruchom serię; archiwum bez planu nie daje oceny.", True),
            "baseline": ("Uruchom zatwierdzoną bazę OMP na tych samych przypadkach albo podaj jej profil.", True),
            "conditions": ("Uruchom serię ponownie na wersji i warunkach z planu.", True),
            "evidence": ("Przywróć brakujący lub zmieniony dowód; jeśli się nie da, zacznij nową serię.", True),
            "format": ("Popraw wskazane pole zapisu i zbuduj raport ponownie.", False),
        }[group]
    if item["blocker"] == "sample_too_small":
        return "Zaplanuj co najmniej 2 pary.", True
    if item["regressions"]:
        return "Sprawdź te przypadki przed wydaniem.", False
    if item["preliminary"]:
        return "Uruchom pełną próbę na zestawie zamkniętym.", True
    missing = [label for key, label in (("cost", "kosztu"), ("time", "czasu")) if item[key]["status"] == "missing"]
    if missing:
        return f"Uzupełnij pomiar {' i '.join(missing)}.", True
    if item["reliability"]["worse"]:
        return "Sprawdź nieukończone próby badanej wersji.", False
    return None


def _next_requirement(page: _Page) -> dict | None:
    if page.scope:
        unmet = next((r for r in page.scope["requirements"] if r["state"] == "unmet"), None)
        if unmet is not None:
            return unmet
    return next(iter(page.overview["unchecked"]), None)


def _focus(page: _Page, blocker: dict | None, requirement: dict | None) -> _Series | None:
    if blocker:
        return page.omp.get(blocker["series_id"])
    fallback = next(iter(page.omp.values()), None)
    if requirement:
        return fallback
    if (readiness := page.overview["readiness"]) and readiness["state"] == "blocked":
        pulls = set(readiness["pull_requests"])
        for unit in page.overview["units"]:
            if unit["number"] in pulls:
                for sid in unit["series"]:
                    if (series := page.omp.get(sid)) and (
                        series.item["preliminary"]
                        or series.item["blocker"] is not None
                        or series.item["release"] != "eligible"
                    ):
                        return series
        if readiness["outside"]:
            return page.omp[readiness["outside"][0]]
    return next((series for series in page.omp.values() if _series_action(series)), fallback)


def _next_card(
    page: _Page, focus: _Series | None, blocker: dict | None, requirement: dict | None,
    *, unit_label: str | None, many_units: bool,
) -> tuple[str, list[str]]:
    if requirement:
        name = requirement["name"]
        action = (
            f"Spełnij wymaganie „{name}” i zbuduj raport ponownie." if requirement["state"] == "unmet"
            else f"Sprawdź wymaganie „{name}” i zapisz wynik w zakresie."
        )
        return action, [requirement["detail"]]
    if blocker and blocker["reason"]:
        reason = blocker["reason"]
        action = (
            "Powtórz próbę na SHA wskazanym w zakresie." if reason == "stale_sha"
            else "Uruchom próbę OMP dla tego PR-a."
        )
        lines = [f"{_unit_label(blocker)} · {_reason(reason)}"]
    elif focus:
        step = _series_action(focus)
        if step is None:
            return "W tym zakresie nic nie blokuje.", []
        action, rerun = step
        item = focus.item
        subject = _subject(item)
        name = f"{unit_label} · {subject}" if unit_label and unit_label != subject else subject
        if blocker:
            problem = [name]
            if many_units:
                problem.append(_decision_reason(item))
            if blocker["kind"] == "pull_request" and item["candidate_sha"] != blocker["candidate_sha"]:
                problem.append(_reason("stale_sha"))
            if stop := focus.entry["execution"].get("stop_reason"):
                problem.append(f"Powód zatrzymania: {stop}")
            if item["gap"] and item["gap"]["field"]:
                problem.append(f"Pole: {item['gap']['field']}")
            lines = [" · ".join(problem)]
        elif item["regressions"]:
            lines = [f"{name} · {_regressions(item)}"]
        elif rerun or item["reliability"]["worse"]:
            lines = [name]
        else:
            lines = []
        if not (rerun or item["status"] == "no_data"):
            return action, lines
    else:
        return "Uruchom serię OMP.", ["Kontrole Claude Code nie zastępują próby OMP."] if page.controls else []
    pricing = page.series_price(blocker["series_id"] if blocker else focus.item["series_id"])
    if pricing["state"] == "missing":
        return action, [*lines, "Brak wyceny i prognozy czasu."]
    if pricing["state"] == "mismatch":
        return action, [*lines, "Brak wyceny i prognozy czasu: plik dotyczy innego planu."]
    return action, [*lines, f"Wycena: {_estimate(pricing)}", f"Prognoza: {_forecast(pricing)}"]


def cards(page: _Page) -> list[_Card]:
    """Build the four shared cards, with the same blocker in every answer."""
    blocker = next(iter(page.overview["blockers"]), None)
    requirement = None if blocker else _next_requirement(page)
    focus = _focus(page, blocker, requirement)
    units = page.overview["units"] + page.overview["outside"]
    lead = blocker
    if lead is None:
        if focus is None:
            lead = next(iter(units), None)
        else:
            sid = focus.item["series_id"]
            lead = next(
                unit for unit in units
                if (sid in unit["series"] if unit["kind"] == "pull_request" else sid == unit["series_id"])
            )
    unit_label = _unit_label(lead) if lead and (blocker or len(units) > 1) else None
    answers = (
        _status_card(page, focus, lead, units),
        _quality_card(page, focus, blocker),
        _efficiency_card(page, focus),
        _next_card(page, focus, blocker, requirement, unit_label=unit_label, many_units=len(units) > 1),
    )
    return [(question, fmt(answer), list(map(fmt, lines))) for question, (answer, lines) in zip(_QUESTIONS, answers)]


def _readiness_message(readiness: dict | None) -> str | None:
    if readiness is None:
        return None
    if readiness["state"] == "ready":
        return "Gotowość do wydania: gotowa"
    blockers = [
        *(f"PR #{number}" for number in readiness["pull_requests"]),
        *(f"wymaganie „{name}”" for name in readiness["requirements"]),
        *(f"seria spoza zakresu „{sid}”" for sid in readiness["outside"]),
    ]
    return "Gotowość do wydania: zablokowana: " + "; ".join(blockers)


@dataclass(frozen=True)
class _Jump:
    anchor: str


def _escape(value: object) -> str:
    return escape(fmt(value))


def _cell(value: object) -> str:
    if isinstance(value, _Jump):
        return f'<a href="#{escape(value.anchor)}">Szczegóły</a>'
    return _escape(value)


def _table(headings: Sequence[str], rows: Sequence[tuple]) -> str:
    if not rows:
        return ""
    columns = [i for i in range(len(headings)) if any(row[i] is not None for row in rows)]
    head = "".join(f'<th scope="col">{_escape(headings[i])}</th>' for i in columns)
    body = "".join("<tr>" + "".join(f"<td>{_cell(row[i])}</td>" for i in columns) + "</tr>" for row in rows)
    return f'<div class="scroll" tabindex="0"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _details(title: str, content: str) -> str:
    return f"<details><summary>{escape(title)}</summary>{content}</details>" if content else ""


def _scope_series(label: str, series: _Series, pricing: dict, *, unit: dict | None = None) -> tuple:
    item = series.item
    stale = unit is not None and item["series_id"] in unit["stale_series"]
    efficiency, lines = _efficiency(item, stale=stale)
    measurements = lines[:2]
    if unit and item["candidate_sha"] != unit["candidate_sha"]:
        measurements.append(_reason("stale_sha"))
    return (
        label, _work_labels(item)[0], _status("no_data" if stale else item["status"], item["preliminary"]),
        _QUALITY["not_comparable" if stale else item["quality"]["status"]],
        efficiency,
        " · ".join(measurements) or None,
        _estimate(pricing) if pricing["state"] != "missing" else None,
        _forecast(pricing) if pricing["state"] != "missing" else None,
        _Jump(series.anchor),
    )


def _scope_section(page: _Page) -> str:
    if page.scope is None and len(page.omp) < 2:
        return ""
    rows = []
    if page.scope:
        control_ids = {series.item["series_id"] for series in page.controls}
        for unit in page.overview["units"]:
            label = _unit_label(unit)
            if unit["status"] == "exempt":
                rows.append((label, None, _STATUS["exempt"], None, None, unit["exempt"], None, None, None))
                continue
            for sid in unit["series"]:
                if series := page.omp.get(sid):
                    rows.append(_scope_series(f"{label} · {sid}", series, page.series_price(sid), unit=unit))
                elif sid not in control_ids:
                    pricing = page.series_price(sid)
                    rows.append((
                        f"{label} · {sid}", None, _STATUS["no_data"], _QUALITY["not_comparable"], None,
                        _reason("missing_series"), _estimate(pricing) if pricing["state"] != "missing" else None,
                        _forecast(pricing) if pricing["state"] != "missing" else None, None,
                    ))
            if unit["reason"] == "no_omp":
                rows.append((label, None, _STATUS["no_data"], _QUALITY["not_comparable"],
                             None, _reason("no_omp"), None, None, None))
        for unit in page.overview["outside"]:
            sid = unit["series_id"]
            rows.append(_scope_series(f"Poza zakresem · {sid}", page.omp[sid], page.series_price(sid)))
    else:
        rows.extend(_scope_series(sid, series, page.series_price(sid)) for sid, series in page.omp.items())
    table = _table((
        "PR / seria", "Rodzaj", "Czy jest OK?", "Jakość", "Koszt i czas", "Pomiary lub powód",
        "Koszt brakujących prób", "Prognoza czasu", "Seria",
    ), rows)
    requirements = page.scope["requirements"] if page.scope else []
    entries = "".join(
        f"<li>{_escape(r['name'])}: {_REQUIREMENTS[r['state']]} · {_escape(r['detail'])}</li>"
        for r in requirements
    )
    requirement_list = f"<h3>Wymagania gotowości do wydania</h3><ul>{entries}</ul>" if entries else ""
    return f"<section><h2>Zakres</h2>{table}{requirement_list}</section>"


def _range(row: dict, arm: str) -> str | None:
    value = row["values"].get(arm)
    if value and value.get("min") is not None and value.get("max") is not None:
        return f"{_quantity(value['min'], row['unit'])}–{_quantity(value['max'], row['unit'])}"
    return None


def _quality_detail(item: dict, *, compare: bool) -> str:
    date = f"<p>Data serii: {_escape(item['date'])}</p>" if item["date"] else ""
    rows = []
    for row in item["quality"]["metrics"]:
        threshold = (
            "bez progu A/A, nie oceniamy" if row["threshold"] is None else
            f"{_delta(row['threshold'], row['unit'], signed=False)} · {fmt(item['baseline_id'])}"
        )
        rows.append((
            row["metric"], _arm_value(row, "baseline"), _arm_value(row, "candidate"),
            _change(row) if compare else None,
            threshold, _SCOPE[row["scope"]], _range(row, "baseline"), _range(row, "candidate"),
            _reason(row["reason"]) if row["reason"] else None,
        ))
    metrics = _table((
        "Metryka jakości", "Przed", "Po", "Zmiana", "Próg i baza", "Zakres", "Min–max bazy", "Min–max badanej", "Uwaga",
    ), rows)
    reliability = _table(("Niezawodność", "Próby", "Nieukończone", "Przekroczony czas", "Ponowienia"), [
        (_ARM.get(arm, arm), *(_decimal(counts[field], 0) for field in ("attempts", "unfinished", "timeouts", "retries")))
        for arm, counts in item["reliability"]["arms"].items()
    ])
    if reliability:
        if _has_unfinished_threshold(item):
            reliability += "<p>Próg nieukończonych powtórek jest w tabeli metryk.</p>"
        else:
            reliability += "<p>Niezawodność pokazujemy bez ustalonego progu.</p>"

    approval = f"<p>{_escape(_upper_first(label))}</p>" if (label := _baseline_approval(item)) else ""
    return _details("Jakość i niezawodność", date + approval + metrics + reliability)


def _p95(row: dict, arm: str) -> str | None:
    metric = row["values"].get(arm, {})
    if metric.get("p95") is not None:
        return elapsed(metric["p95"])
    if reason := metric.get("p95_reason"):
        return _reason(reason)
    return None


def _work_detail(item: dict, *, compare: bool) -> str:
    _, cost, time = _work_labels(item)
    work, wait = item["cost"], item["time"]
    if work["basis"] and work["status"] != "not_applicable":
        cost += f" · {_BILLING[work['basis']]}"
    extra_arms = sorted((work["values"].keys() | wait["values"].keys()) - set(ARMS))
    arms = (*ARMS, *extra_arms)
    rows = []
    for label, row in ((cost, work), (time, wait)):
        if row["status"] == "not_applicable":
            rows.append((label, *((None,) * len(arms)), None, _reason("no_model")))
        elif row["values"]:
            rows.append((
                label, *(_arm_value(row, arm) for arm in arms),
                _change(row, percent=True) if compare else None,
                _reason(row["reason"]) if row["reason"] else None,
            ))
    p95 = tuple(_p95(wait, arm) for arm in arms)
    if any(value is not None for value in p95):
        rows.append(("Czas p95", *p95, None, None))
    per_finding = item["experiment"]["per_finding"]
    if per_finding:
        rows.append(("Koszt za potwierdzone ustalenie",
                     *(metric_value(per_finding[arm], work["unit"]) if arm in per_finding else None for arm in arms),
                     None, None))
    headings = ("Pomiar", "Baza", "Badana wersja", *extra_arms, "Zmiana", "Uwaga")
    return _details("Koszt i czas pracy", _table(headings, rows))


def _experiment_detail(item: dict, pricing: dict) -> str:
    experiment = item["experiment"]
    costs = _table(("Podstawa rozliczenia", "Okno", "Łącznie", *_CHARGE_SCOPES.values()), [
        (_BILLING[total["basis"]], total["window"] or None, _quantity(total["total"], total["unit"]),
         *(_quantity(total["scopes"][key], total["unit"]) if key in total["scopes"] else None
           for key in _CHARGE_SCOPES))
        for total in experiment["totals"]
    ])
    timing = experiment["duration_s"]
    time = f"<p>Czas całego eksperymentu: {_escape(metric_value(timing, 's'))}</p>" if timing["value"] is not None else ""
    if not (costs or time or pricing["state"] != "missing"):
        return ""
    avoided = pricing["avoided"]
    avoided_text = _money(avoided["api_usd"], avoided["plan_usd"]) if avoided is not None else "nieznany"
    extra = f"<p>Koszt uniknięty: {_escape(avoided_text)}</p>"
    if pricing["state"] != "missing":
        extra += f"<p>Koszt brakujących prób: {_escape(_estimate(pricing))} · {_escape(_forecast(pricing))}</p>"
    return _details("Koszt i czas całego eksperymentu", costs + time + extra)


def _cases_detail(item: dict) -> str:
    keys = ("planned", "successes", "failures", "disputed", "timeouts", "unfinished", "missing")
    rows = [
        (case["case_id"], case["case_version"], _SCOPE[case["scope"]], _ARM[arm],
         *(_decimal(counts[key], 0) for key in keys), ", ".join(counts["evidence"]) or None)
        for case in item["cases"] for arm, counts in case["arms"].items()
    ]
    return _details("Przypadki", _table((
        "Przypadek", "Wersja", "Zakres", "Wersja badana lub baza", "Plan", "Sukcesy", "Porażki", "Bez rozstrzygnięcia",
        "Przekroczony czas", "Nieukończone", "Brakujące", "Dowody",
    ), rows))


def _history_detail(entry: dict, previous: list[dict], *, stale: bool) -> str:
    if not previous or entry["plan"] is None:
        return ""
    past = history(entry, previous)
    if len(past) < 2:
        return ""
    rows = []
    for row in past:
        compare = not (stale and row is past[-1])
        metric = row["metric"]
        reason = row["reason"] if compare else "stale_sha"
        baseline = None
        if compare and row["baseline_changed"]:
            baseline = "Zmieniona baza"
            if row["baseline_delta"] is not None:
                baseline += f": {_delta(row['baseline_delta'], metric['unit'])}"
        rows.append((
            row["date"], row["series_id"], row["candidate_id"], row["baseline_id"],
            f"{metric['metric']}: {_values(metric, compare=compare)}" if metric else None,
            baseline,
            _cost_values(row["cost"], compare=compare),
            _values(row["time"], percent=True, compare=compare),
            f"{_reason(reason)} ({reason})" if reason else None,
        ))

    return _details("Historia", _table((
        "Data", "Seria", "Badana wersja", "Baza", "Jakość i zmiana względem własnej bazy",
        "Zmiana bazy", "Koszt", "Czas", "Powód braku porównania",
    ), rows))


def _series_section(series: _Series, pricing: dict, previous: list[dict], *, stale: bool) -> str:
    entry, item = series.entry, series.item
    status = _status("no_data" if stale else item["status"], item["preliminary"])
    quality = _QUALITY["not_comparable" if stale else item["quality"]["status"]]
    result = f"{status} · {quality}"
    if stale:
        result += f": {_reason('stale_sha')}"
    title = f"{item['series_id']} · {_work_labels(item)[0]}"
    comparison = ""
    subject_type = item["subject"]["type"]
    if subject_type in ("harness", "configuration"):
        comparison = f"<p>{_escape(_subject(item, versions=True))}</p>"
    if subject_type == "configuration":
        comparison += "<p>Wynik dotyczy całej konfiguracji, a nie pojedynczej roli.</p>"
    gaps = _details("Braki", _table(("Kod", "Pole", "Próba"), [
        (issue["code"], issue.get("field"), issue.get("attempt_id")) for issue in entry["reasons"]
    ]))
    return (
        f'<section id="{escape(series.anchor)}"><h2>{_escape(title)}</h2>'
        f'<p>{_escape(result)}.</p>'
        + comparison + _quality_detail(item, compare=not stale) + _work_detail(item, compare=not stale)
        + _experiment_detail(item, pricing) + _cases_detail(item)
        + _history_detail(entry, previous, stale=stale) + gaps + "</section>"
    )


def _controls_section(controls: list[_Series]) -> str:
    if not controls:
        return ""
    table = _table(("Seria", "Przedmiot kontroli", "Wynik", "Powód", "Próba"), [
        (item["series_id"], _subject(item, versions=True), _status(item["status"], item["preliminary"]),
         _decision_reason(item), _sample(item))
        for series in controls for item in (series.item,)
    ])
    return ("<section><h2>Zgodność z Claude Code</h2><p>Te kontrole nie wpływają na odpowiedzi "
            f"i nie zastępują bazy OMP.</p>{table}</section>")


def render_page(
    result: dict, *, scope: dict | None, estimates: dict[str, dict], previous: list[dict],
    skipped: list[tuple[str, str]], report_id: str, result_sha: str, source_html: str,
) -> tuple[str, str]:
    """Render summary.txt and the full Polish HTML report."""
    omp, controls, assessments, prices = {}, [], [], {}
    for entry in result["series"]:
        item = assess(entry)
        sid = item["series_id"]
        assessments.append(item)
        series = _Series(entry, item, f"s-{len(omp) + 1}")
        if item["control"]:
            controls.append(series)
        else:
            omp[sid] = series
        prices[sid] = price(estimates.get(sid), entry["plan"], execution=entry["execution"])
    for sid, estimate in estimates.items():
        if sid not in prices:
            prices[sid] = price(estimate, None)
    page = _Page(scope, overview(assessments, scope), omp, controls, prices)
    answers = cards(page)
    identity = f"{report_id} · SHA-256 result.json: {result_sha}"
    header = [_TITLE, fmt(identity)]
    readiness = page.overview["readiness"]
    if result["synthetic"]:
        header.append("Dane syntetyczne, nie są dowodem do wydania")
        if readiness is not None and readiness["state"] == "ready":
            readiness = None
    if state := _readiness_message(readiness):
        header.append(fmt(state))
    omissions = [f"{fmt(path)} ({fmt(code)})" for path, code in skipped]
    text = ["\n".join(header)]
    text.extend("\n".join((question, answer, *lines)) for question, answer, lines in answers)
    if omissions:
        text.append("Pominięte pliki historii:\n" + "\n".join(omissions))

    html = [
        '<!doctype html><html lang="pl"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        f"<title>{_TITLE}</title><style>{STYLE}</style></head><body><main>",
        f'<header><h1>{_TITLE}</h1><p class="identity">{escape(header[1])}</p>',
        *(f"<p>{escape(line)}</p>" for line in header[2:]),
        '</header><div class="cards">',
    ]
    for question, answer, lines in answers:
        html.append(f'<article class="card"><h2>{escape(question)}</h2><p class="answer">{escape(answer)}</p>')
        if lines:
            html.append("<ul>" + "".join(f"<li>{escape(line)}</li>" for line in lines) + "</ul>")
        html.append("</article>")
    html.extend(("</div>", _scope_section(page)))
    html.extend(
        _series_section(series, prices[sid], previous, stale=sid in page.overview["stale_series"])
        for sid, series in omp.items()
    )
    html.append(_controls_section(controls))
    if omissions:
        html.append("<section><h2>Pominięte pliki historii</h2><ul>" + "".join(
            f"<li>{escape(line)}</li>" for line in omissions
        ) + "</ul></section>")
    html.append('<details lang="en"><summary lang="pl">Dane źródłowe w formacie kontraktu</summary>')
    html.extend((source_html, "</details></main></body></html>"))
    return "\n\n".join(text) + "\n", "".join(html)
