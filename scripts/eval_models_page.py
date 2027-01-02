"""Render a Polish model comparison without re-assessing the recorded results."""

from collections.abc import Iterable
from decimal import Decimal
from html import escape
from textwrap import wrap

from eval_models import REASONS, difference_label
from eval_page import amount, elapsed, metric_value
from eval_views import fmt


_STYLE = """
*{box-sizing:border-box}
html{font-size:clamp(18px, 1.15vw, 24px);background:#f3f6fa;color:#192a3b}
body{margin:0;font:1rem/1.45 system-ui,sans-serif}
main{max-width:100rem;margin:auto;padding:clamp(.65rem,2vw,2rem)}
header,main>section{padding:clamp(.85rem,2vw,2rem);background:#fff;border:1px solid #d5dfeb;border-radius:.65rem;margin:0 0 1rem}
header{border-top:.23rem solid #006750}
h1,h2,h3,h4,h5{line-height:1.2;overflow-wrap:anywhere}
h1,h2{margin-top:0} h3{margin:1rem 0 .45rem} h4,h5{margin:.85rem 0 .4rem}
p,ul,dl{margin:.45rem 0 .8rem;overflow-wrap:anywhere}
nav ul{display:flex;flex-wrap:wrap;gap:.45rem 1rem;list-style:none;padding:0;margin:0}
a{color:#075b94;text-underline-offset:.14em} a:focus-visible,.table-wrap:focus-visible{outline:2px solid #075b94}
.notice{padding:.45rem .7rem;border-left:.23rem solid #805100;background:#fbf4e3}
article+article{border-top:1px solid #d5dfeb;margin-top:1.3rem;padding-top:.45rem}
dt{font-weight:650} dd{margin:0 0 .5rem}
.summary{padding:.85rem 1rem;border:1px solid #aacdc4;border-left:.23rem solid #006750;border-radius:.35rem}
.summary h3,.summary h4{margin-top:0} .summary dl,.summary dd:last-child,.summary ul{margin-bottom:0}
.table-wrap{margin:.7rem 0 1rem}
table{width:100%;border-spacing:0;text-align:left;font-variant-numeric:tabular-nums}
caption{text-align:left;font-weight:650;padding-bottom:.35rem}
th,td{padding:.45rem .55rem;border-bottom:1px solid #d5dfeb;vertical-align:top;overflow-wrap:break-word}
td ul{overflow-wrap:break-word}
.nowrap,.trial-counts li{white-space:nowrap}
thead th{background:#e8eef6} tbody th{background:#f4f7fb} .matrix{table-layout:fixed}
.matrix col:first-child{width:23%}
.model+.model{margin-top:.45rem;padding-top:.45rem;border-top:1px solid #d5dfeb}
.subline,.effort,.note{display:block;font-size:.88em} .note{color:#3d4f63}
.status{background:#fff;font-weight:650}
.better{color:#006750}.same{color:#3d4f63}.worse{color:#a62315}
.insufficient{color:#805100}.untested{color:#5b6675}
figure{margin:.8rem 0 1rem;padding:.45rem;border:1px solid #d5dfeb}
figure svg{display:block;width:100%;height:auto} figcaption{font-size:.88em}
.technical dd{font: .85em/1.4 ui-monospace,monospace}
@media screen{
  .table-wrap{overflow-x:auto}
  table{min-width:42rem}
  .matrix{min-width:calc((var(--vendors) + 1) * 12rem)}
  .matrix th:first-child{position:sticky;left:0;box-shadow:1px 0 #d5dfeb;z-index:1}
  figure{overflow-x:auto} figure svg{min-width:40rem}
}
@page {size: A4 landscape; margin: 10mm}
@media print{
  *{print-color-adjust:exact;-webkit-print-color-adjust:exact}
  html{font-size:11pt;background:#fff} main{max-width:none;padding:0}
  header,main>section{border:0;border-radius:0;padding:0}
  main>section+section{break-before:page}
  nav,.print-help{display:none}
  .table-wrap{overflow:visible} table{width:100%;min-width:0;font-size:9pt}
  thead{display:table-header-group;break-after:avoid} tr,figure,.summary{break-inside:avoid}
  h2,h3,h4,h5,caption,dt{break-after:avoid}
  figure svg{max-height:160mm}
}
"""

_CURRENT = "używany dziś"
_REFERENCE = "punkt odniesienia"
_NOT_DESCRIBED = "jeszcze nie opisano"
_NOT_DECIDED = "jeszcze nie ustalono"
_NOT_MEASURED = "nie zmierzono"
_CHECKERS = {"test": "test automatyczny", "person": "człowiek", "model": "inny model"}
_PILOT_RATINGS = {"continue": "warto dalej testować", "stop": "nie warto dalej testować", "insufficient": "za mało danych"}
_PILOT_STYLE = {"continue": "better", "stop": "worse"}
_COLUMNS = (("measure", "Wynik"), ("cost", "Koszt"), ("time", "Czas"))
_EXTREMES = (("best", "Kto wypadł najlepiej?"), ("worst", "Kto wypadł najgorzej?"), ("cost", "Ile kosztowała różnica?"))
_CHART_COLORS = {"better": "#006750", "same": "#3d4f63", "worse": "#a62315", "insufficient": "#805100"}
_BAR_WIDTH = 82
_Number = Decimal | int


def _text(value: object) -> str:
    return escape(fmt(value))


def _link(anchor: str, label: str) -> str:
    return f'<a href="#{_text(anchor)}">{_text(label)}</a>'


def _p(value: object) -> str:
    return f"<p>{_text(value)}</p>"


def _list(values: Iterable[object], *, css_class: str = "") -> str:
    start = f'<ul class="{_text(css_class)}">' if css_class else "<ul>"
    return start + "".join(f"<li>{_text(value)}</li>" for value in values) + "</ul>"


def _definitions(pairs: Iterable[tuple[str, object]]) -> str:
    return "<dl>" + "".join(f"<dt>{_text(label)}</dt><dd>{_text(value)}</dd>" for label, value in pairs) + "</dl>"


def _section(anchor: str, title: str, body: str) -> str:
    return f'<section id="{_text(anchor)}"><h2>{_text(title)}</h2>{body}</section>'


def _table(
    headings: Iterable[str], rows: Iterable[tuple[str, ...]], *, caption: str, vendor_count: int = 0,
) -> str:
    matrix = f' class="matrix" style="--vendors:{_text(vendor_count)}"' if vendor_count else ""
    columns = f'<colgroup><col><col span="{_text(vendor_count)}"></colgroup>' if vendor_count else ""
    head = "".join(f'<th scope="col">{_text(label)}</th>' for label in headings)
    body = "".join(
        f'<tr><th scope="row">{first}</th>' + "".join(f"<td>{cell}</td>" for cell in rest) + "</tr>"
        for first, *rest in rows
    )
    return (f'<div class="table-wrap" tabindex="0" role="region" aria-label="{_text(caption)}"><table{matrix}>'
            f'<caption>{_text(caption)}</caption>{columns}<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')


def _reading(reading: dict | None, *, nowrap: bool = False) -> str:
    value = _text(reading["display"] if reading is not None else None)
    return f'<span class="nowrap">{value}</span>' if nowrap else value


def _badge(label: str, color: str = "same") -> str:
    return f'<span class="status {_text(color)}">{_text(label)}</span>'


def _model_block(block: dict, ratings: dict, stage: str, *, pilot: bool, separate: bool) -> str:
    rating = block["rating"]
    bits = [f'<div class="model"><strong>{_text(block["name"])}</strong> ']
    if rating is None:
        bits.append(_badge(_CURRENT if not separate and block["current"] else _REFERENCE))
    else:
        if block["current"]:
            bits.append(_badge(_CURRENT))
            bits.append(" · ")
        if rating == "separate":
            bits.append(_link(stage, ratings[rating]))
        else:
            bits.append(_badge(ratings[rating], _PILOT_STYLE.get(rating, rating)))

    if (measure := block["measure"]) is not None:
        label = f'{_text(measure["label"])}: ' if pilot and measure.get("label") else ""
        bits.append(f'<span class="subline">{label}{_reading(measure)}</span>')
    if block["cost"] is not None or block["time"] is not None:
        bits.append(f'<span class="effort">{_reading(block["cost"])} · {_reading(block["time"])}</span>')
    if block["note"] is not None:
        bits.append(f'<span class="note">{_text(block["note"])}</span>')
    if rating == "untested":
        bits.extend(f'<span class="subline">{_link("pilot", "wstępny pilot: " + _PILOT_RATINGS[verdict])}</span>'
                    for verdict in dict.fromkeys(block["pilot"]))

    return "".join(bits) + "</div>"


def _stage_anchor(stage: str) -> str:
    return "etap-" + stage


def _matrix(
    rows: list[dict], stages: dict, parts: dict, vendors: list[dict], ratings: dict, *, pilot: bool = False,
) -> str:
    def row_cells(row: dict) -> tuple[str, ...]:
        stage = row["stage"]
        anchor = _stage_anchor(stage)
        title = _link(anchor, stages[stage]["name"])
        separate = not pilot and bool(row["differences"])
        if not pilot:
            part = parts[row["part"]]
            parts_of_title = (
                part["name"], row["label"] if separate else None,
                f'Wynik: {row["measure_label"]}' if row["measure_label"] is not None else None,
                f'Koszt: {row["cost_per"]}' if row["cost_per"] is not None else None,
            )
            title += "".join(f'<span class="subline">{_text(line)}</span>' for line in parts_of_title if line is not None)
        empty = "nie w tej serii" if separate else "nie wybrano modelu"
        if pilot:
            empty = "brak wyniku pilota"

        return (title, *(
            "".join(_model_block(block, ratings, anchor, pilot=pilot, separate=separate)
                    for block in row["cells"][vendor["id"]]) or _text(empty)
            for vendor in vendors
        ))

    caption = "Wyniki wstępne według etapu i dostawcy" if pilot else "Wyniki według etapu i dostawcy"
    return _table(("Etap", *(vendor["name"] for vendor in vendors)), (row_cells(row) for row in rows),
                  caption=caption, vendor_count=len(vendors))


def _summary(summary: dict, level: int) -> str:
    answers = "".join(f'<dt>{_text(label)}</dt><dd>{_text(summary[key]["text"])}</dd>' for key, label in _EXTREMES)
    return (f'<div class="summary"><h{level}>W skrócie</h{level}><dl>{answers}'
            f'<dt>Czego jeszcze nie wiemy?</dt><dd>{_list(summary["unknown"])}</dd></dl></div>')


def _series_notes(entry: dict) -> str:
    notes = entry["notes"]
    if entry["reason"] is not None:
        return _list((REASONS[entry["reason"]], *notes))
    return _list(notes) if notes else _text(None)


def _series_table(
    group: dict, vendors_by_model: dict[str, str], ratings: dict, untested: Iterable[tuple[str, str, bool]],
    *, configurations: bool,
) -> str:
    def prefix(name: str, vendor: str) -> tuple[str, ...]:
        return (_text(name),) if configurations else (_text(name), _text(vendor))

    empty = _text(None)
    reference = group["reference"]
    main = group["kind"] == "main"
    rows = []
    if reference is not None:
        subject = reference["subject"]
        rows.append((*prefix(subject["name"], vendors_by_model.get(subject["model"], "")),
                     _badge(_CURRENT if main else _REFERENCE),
                     *(_reading(reference[key], nowrap=key == "time") for key, _ in _COLUMNS), empty, empty))
    for entry in group["entries"]:
        subject, runs, rating = entry["subject"], entry["runs"], entry["rating"]
        trials = _list((f"zadania: {runs['cases']}", f"oceniono: {runs['assessed']} z {runs['planned']}",
                        f"uruchomienia: {runs['attempts']}", f"nieukończone: {runs['unfinished']}"),
                       css_class="trial-counts")
        rows.append((*prefix(subject["name"], vendors_by_model.get(subject["model"], "")), _badge(ratings[rating], rating),
                     *(_reading(entry[key], nowrap=key == "time") for key, _ in _COLUMNS), trials, _series_notes(entry)))
    for name, vendor, current in untested:
        status = _badge(ratings["untested"], "untested")
        if current:
            status = _badge(_CURRENT) + " · " + status
        rows.append((*prefix(name, vendor), status, *((empty,) * 5)))

    kind = ("Konfiguracja",) if configurations else ("Model", "Dostawca")
    details = []
    if group["differences"]:
        details.append(_p("Różnice względem serii głównej: " + difference_label(group["differences"]) + "."))
    if group["preliminary"]:
        details.append(_p("To wynik wstępny, sprzed próby końcowej."))
    if reference is not None:
        details.append(_p(f"Wynik: {group['measure_label']}. Koszt {group['cost_per']}."))

    return "".join(details) + _table((*kind, "Ocena", "Wynik", "Koszt", "Czas", "Próby", "Uwagi"),
                                     rows, caption=group["label"])


def _bounds(reading: dict) -> tuple[_Number | None, _Number | None]:
    if "value" in reading:
        # A single series can carry min/max for its attempts; plot only its summary value.
        return reading["value"], reading["value"]
    return reading["min"], reading["max"]


def _svg_label(x: int, y: int, value: str, *, width: int, max_lines: int | None = None) -> tuple[str, int]:
    """Return a text label and the baseline of its last visible line."""
    formatted = fmt(value)
    lines = wrap(formatted, width, max_lines=max_lines, placeholder="…")
    if not lines or (len(lines) == 1 and lines[0] == formatted):
        return f'<text x="{x}" y="{y}">{escape(formatted)}</text>', y

    line_height = 13
    spans = "".join(f'<tspan x="{x}" dy="{line_height if i else 0}">{escape(line)}</tspan>'
                    for i, line in enumerate(lines))
    return f'<text y="{y}" aria-label="{escape(formatted)}">{spans}</text>', y + line_height * (len(lines) - 1)


def _chart_panel(rows: list[dict], key: str, label: str, x: int) -> str:
    bounds = [_bounds(row[key]) for row in rows]
    maximum = 1 if any(row[key]["unit"] == "fraction" for row in rows) else max(
        (high for _, high in bounds if high is not None), default=0,
    )
    bits = [f'<text x="{x}" y="25" font-weight="700">{_text(label)}</text>']
    for i, (row, (low, high)) in enumerate(zip(rows, bounds, strict=True)):
        y = 44 + 44 * i
        if low is not None and high is not None:
            start = _BAR_WIDTH * float(low / maximum) if maximum else 0.0
            color = _CHART_COLORS.get(row.get("rating"), "#3d4f63")
            bits.append(f'<rect x="{x}" y="{y}" width="{start:.6f}" height="12" fill="{color}"/>')
            if low != high:
                end = _BAR_WIDTH * float(high / maximum)
                bits.append(f'<line x1="{x + start:.6f}" x2="{x + end:.6f}" y1="{y + 6}" y2="{y + 6}" '
                            f'stroke="{color}" stroke-width="2"/>')
        reading, _ = _svg_label(x + _BAR_WIDTH + 8, y + 10, row[key]["display"], width=24)
        bits.append(reading)

    return "".join(bits)


def _chart(title: str, group: dict, ratings: dict) -> str:
    rows = [group["reference"], *group["entries"]]
    height = 56 + 44 * len(rows)
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" role="img" viewBox="0 0 960 {height}" '
           f'font-family="system-ui,sans-serif" font-size="12" fill="#192a3b"><title>{_text(title)}</title>']
    for i, row in enumerate(rows):
        y = 50 + 44 * i
        rating = row.get("rating")
        status = ratings[rating] if rating is not None else _CURRENT
        name, baseline = _svg_label(12, y, row["subject"]["name"], width=28, max_lines=2)
        color = _CHART_COLORS.get(rating, "#3d4f63")
        svg.extend((name, f'<text x="12" y="{baseline + 14}" fill="{color}">{_text(status)}</text>'))
    svg.extend(_chart_panel(rows, key, label, 206 + 250 * i) for i, (key, label) in enumerate(_COLUMNS))
    return "".join(svg) + "</svg>"


def _part(
    part: dict, title: str, chart_id: str, charts: dict[str, str], ratings: dict, vendors_by_model: dict[str, str],
    untested: Iterable[tuple[str, str, bool]], *, level: int, configurations: bool = False,
) -> str:
    main, *other = part["groups"]
    html = [_summary(part["summary"], level),
            _series_table(main, vendors_by_model, ratings, untested, configurations=configurations)]
    if main["reference"] is not None:
        svg = charts[chart_id] = _chart(title, main, ratings)
        html.append(f'<figure>{svg}<figcaption>{_text(title)} · {_text(main["measure_label"])} · '
                    f'Koszt {_text(main["cost_per"])}</figcaption></figure>')
    for kind, label in (("direct", "Bezpośrednie porównania"), ("separate", "Osobne serie")):
        groups = [group for group in other if group["kind"] == kind]
        if groups:
            html.append(f"<h{level}>{_text(label)}</h{level}>")
            html.extend(_series_table(group, vendors_by_model, ratings, (), configurations=configurations)
                        for group in groups)

    return "".join(html)


def _stage(
    stage: dict, title: str, models: dict, vendors_by_model: dict[str, str], ratings: dict, charts: dict[str, str],
) -> str:
    body = [_definitions((
        ("Co robi model?", stage["task"]),
        ("Przykład", stage["example"] if stage["example"] is not None else _NOT_DESCRIBED),
        ("Co uznajemy za sukces?", stage["success"] if stage["success"] is not None else _NOT_DESCRIBED),
        ("Kto to sprawdził?", ", ".join(_CHECKERS[checker] for checker in stage["checked_by"]) or _NOT_DECIDED),
        ("Typowy błąd", stage["typical_error"] if stage["typical_error"] is not None else _NOT_DESCRIBED),
    ))]
    for part in stage["parts"]:
        name = part["name"]
        chart_title = f"{title} — {stage['name']}" + (f": {name}" if name is not None else "")
        untested_ids = part["untested"] if part["groups"][0]["reference"] is None else ()
        untested = ((models[mid]["name"], vendors_by_model[mid], mid == stage["current"]) for mid in untested_ids)
        heading = f"<h3>{_text(name)}</h3>" if name is not None else ""
        content = _part(part, chart_title, part["id"], charts, ratings, vendors_by_model, untested,
                        level=4 if heading else 3)
        body.append(f"<article>{heading}{content}</article>")

    return _section(_stage_anchor(stage["id"]), stage["name"], "".join(body))


def _configurations(configs: dict, title: str, ratings: dict, charts: dict[str, str]) -> str:
    name = "Całe konfiguracje"
    body = _p("Wynik dotyczy całego zestawu, a nie pojedynczego modelu.")
    if configs["items"]:
        body += _definitions((item["name"], item["description"]) for item in configs["items"])
        untested_ids = set(configs["untested"])
        untested = ((item["name"], "", False) for item in configs["items"] if item["id"] in untested_ids)
        body += _part(configs, f"{title} — {name}", "configurations", charts, ratings, {}, untested,
                      level=3, configurations=True)
    else:
        body += _p("Nie testowano jeszcze całych konfiguracji.") + _list(configs["summary"]["unknown"])

    return _section("konfiguracje", name, body)


def _pilot_details(result: dict, stage: str) -> str:
    candidate = result["candidate"]["name"]
    baseline = result["baseline"]["name"] if result["baseline"] is not None else _NOT_DECIDED
    details = [
        ("Etap", stage), ("Pilot", result["pilot"]), ("Model", candidate), ("Porównano z", baseline),
        ("Werdykt", _PILOT_RATINGS[result["verdict"]]),
    ]
    reason = result["reason"]
    if reason is not None:
        details.append(("Przyczyna", reason))

    rows = []
    for measure in result["measures"]:
        readings = (_text(metric_value({"value": measure[side]}, measure["unit"]))
                    if measure[side] is not None else _text(_NOT_MEASURED) for side in ("candidate", "baseline"))
        rows.append((_text(measure["label"]), *readings))
    for key, label, formatter in (("cost_usd", "średni koszt próby", amount), ("wall_s", "średni czas próby", elapsed)):
        readings = (_text(formatter(value) if value is not None else _NOT_MEASURED)
                    for value in (result[key]["candidate"], result[key]["baseline"]))
        rows.append((_text(label), *readings))
    counts = [f"pary zadanie–powtórka: {result['pairs']}"]
    if result["complete_pairs"] is not None:
        counts.append(f"pełne zestawy: {result['complete_pairs']}")
    counts.extend((f"próby: {result['attempts']}", f"nieukończone próby: {result['unfinished']}"))
    heading = f"{stage}: {candidate}"
    return (f"<article><h3>{_text(heading)}</h3>{_definitions(details)}"
            + _table(("Miara", candidate, baseline), rows, caption="Pomiary obu stron") + _list(counts) + "</article>")


def _pilot(pilot: dict, stages: dict, vendors: list[dict]) -> str:
    body = _p("To wyniki wstępne. Pilot odpowiada tylko na pytanie, czy model warto dalej testować. "
              "Nie łączymy go z późniejszymi seriami.")
    if pilot["rows"]:
        body += _p("W tabeli podano średni koszt próby i średni czas próby.")
        body += _matrix(pilot["rows"], stages, {}, vendors, _PILOT_RATINGS, pilot=True)
        body += "".join(_pilot_details(result, stages[result["stage"]]["name"]) for result in pilot["results"])
    else:
        body += _p("Nie ma jeszcze wyników pilota.")

    return _section("pilot", "Wstępne próby (pilot)", body)


def _glossary(terms: list[dict], models: list[dict], vendors: dict) -> str:
    descriptions = _definitions((term["term"], term["meaning"]) for term in terms)
    catalog = _table(("Model", "Dostawca", "Producent"), (
        (_text(model["name"]), _text(vendors[model["vendor"]]["name"]), _text(vendors[model["vendor"]]["producer"]))
        for model in models
    ), caption="Modele i ich producenci")
    return _section("slowniczek", "Słowniczek", descriptions + catalog)


def _technical_entry(entry: dict, label: str) -> str:
    technical = entry["technical"]
    heading = f"{label}: {entry['subject']['name']}"
    missing = {key: entry[key]["reason"] for key, _ in _COLUMNS if entry[key]["reason"] is not None}
    return f'<article class="technical"><h3>{_text(heading)}</h3>' + _definitions((
        ("Identyfikator bazy", technical["baseline_id"]), ("SHA kandydata", technical["candidate_sha"]),
        ("SHA-256 planu", technical["plan_sha256"]), ("SHA-256 wyniku", technical["result_sha256"]),
        ("Poziom", technical["level"]), ("Podział zadań", technical["split"]), ("Role", technical["roles"]),
        ("Metryki i progi", technical["thresholds"]), ("Kody braków", technical["gaps"]),
        ("Kod przyczyny oceny", entry["reason"]), ("Kody braków pomiaru", missing),
    )) + "</article>"


def _technical(doc: dict) -> str:
    body = []
    if (approval := doc["approval"]) is not None:
        body.append(_p(f"Zgoda na opisy zadań: {approval['date']} · {approval['ref']}"))
    selectors = [(model, selector) for model in doc["models"] for selector in model.get("selectors", ())]
    if selectors:
        body.append(_table(("Model", "Selektor"), ((_text(model["name"]), _text(selector)) for model, selector in selectors),
                           caption="Selektory modeli"))
    files = [("Wynik serii", source) for source in doc["results"]]
    files.extend((f"Pilot: {pilot['name']}", source) for pilot in doc["pilot"]["pilots"] for source in pilot["sources"])
    if files:
        body.append(_table(("Plik", "Źródło", "SHA-256"), (
            (_text(file["name"]), _text(kind), _text(file["sha256"])) for kind, file in files
        ), caption="Pliki wejściowe"))
    areas = [(stage["name"], part) for stage in doc["stages"] for part in stage["parts"]]
    areas.append(("Całe konfiguracje", doc["configurations"]))
    for area, part in areas:
        part_name = part.get("name")
        name = f"{area} — {part_name}" if part_name is not None else area
        for group in part["groups"]:
            label = f"{name} — {group['label']}"
            body.extend(_technical_entry(entry, label) for entry in group["entries"])
    if not body:
        body.append(_p("Nie ma jeszcze plików z wynikami prób."))

    return _section("dane-techniczne", "Dane techniczne", "".join(body))


def render_comparison(doc: dict) -> tuple[str, dict[str, str]]:
    """Return the offline HTML report and its standalone charts keyed by part ID."""
    title, ratings = doc["title"], doc["ratings"]
    vendors = {vendor["id"]: vendor for vendor in doc["vendors"]}
    models = {model["id"]: model for model in doc["models"]}
    stages = {stage["id"]: stage for stage in doc["stages"]}
    parts = {part["id"]: part for stage in stages.values() for part in stage["parts"]}
    vendors_by_model = {mid: vendors[model["vendor"]]["name"] for mid, model in models.items()}
    charts: dict[str, str] = {}
    links = [("start", "Porównanie etapów"), *((_stage_anchor(sid), stage["name"]) for sid, stage in stages.items()),
             ("konfiguracje", "Całe konfiguracje"), ("pilot", "Wstępne próby (pilot)"), ("slowniczek", "Słowniczek"),
             ("dane-techniczne", "Dane techniczne")]
    html = [
        '<!doctype html><html lang="pl"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        f'<title>{_text(title)}</title><style>{_STYLE}</style></head><body><main>',
        f'<header><h1>{_text(title)}</h1><p>{_text(doc["date"])} · {_text(doc["report_id"])}</p>',
    ]
    if doc["synthetic"]:
        html.append('<p class="notice">Dane przykładowe. Nie opisują prawdziwych modeli.</p>')
    if doc["approval"] is None:
        html.append('<p class="notice">Wersja robocza: opisy zadań czekają na zgodę właściciela.</p>')
    html.extend(('<nav aria-label="Spis treści"><ul>',
                 *(f"<li>{_link(anchor, label)}</li>" for anchor, label in links), '</ul></nav>',
                 '<p class="print-help">Aby zapisać PDF, wydrukuj stronę i wybierz zapis do PDF.</p></header>'))
    start = _p("Wybierz etap w wierszu, a w kolumnie znajdziesz modele danego dostawcy. "
               "Oceny odnoszą się do modelu odniesienia w tym samym wierszu, więc nie porównuj ocen z osobnych serii.")
    start += _matrix(doc["overview"], stages, parts, doc["vendors"], ratings)
    html.append(_section("start", links[0][1], start))
    html.extend(_stage(stage, title, models, vendors_by_model, ratings, charts) for stage in stages.values())
    html.extend((_configurations(doc["configurations"], title, ratings, charts), _pilot(doc["pilot"], stages, doc["vendors"]),
                 _glossary(doc["glossary"], doc["models"], vendors), _technical(doc), "</main></body></html>"))
    return "".join(html) + "\n", charts
