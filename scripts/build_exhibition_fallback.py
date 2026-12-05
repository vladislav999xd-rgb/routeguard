"""Build a self-contained, read-only exhibition page from recorded synthetic AI results."""
from __future__ import annotations

import html
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def load(name):
    return json.loads((ROOT / "docs" / name).read_text(encoding="utf-8"))


def escape(value):
    return html.escape(str(value), quote=True)


def main():
    initial = load("AI_LAB_GIGACHAT_RESULTS_2026_12_05.json")
    exact = next(row for row in initial["records"] if row["case_id"] == "SHOW-02")
    retest = load("AI_LAB_RETEST_COMPARISON_2026_12_06.json")
    relative = next(row for row in retest["records"] if row["case_id"] == "SHOW-03")
    call = load("AI_LAB_FINAL_SHOW12_2026_12_06.json")
    if exact["status"] != "validated" or relative["after"]["status_at_request"] != "validated" or call["status"] != "validated":
        raise ValueError("All three snapshots must be previously validated synthetic results")

    exact_items = exact["actual"]["assignments"]
    relative_result = relative["after"]["server_result_at_request"]
    relative_items = relative_result["assignments"]
    if len(exact_items) != 2 or len(relative_items) != 1 or call["showcase_metrics"]["complete"] is not True:
        raise ValueError("Recorded exhibit outcomes changed; review before rebuilding")
    call_text = call["actual"]

    exact_html = "".join(
        f'<li><b>{escape(item["title"])}</b><span>Цитата: «{escape(item["quote"])}»</span>'
        f'<span>Дата из заключения: {escape(item["due_date"])}</span></li>' for item in exact_items
    )
    relative_html = "".join(
        f'<li><b>{escape(item["title"])}</b><span>Цитата: «{escape(item["quote"])}»</span>'
        f'<span>Серверный расчёт: {escape(item["due_date"])} от 04.12.2026</span></li>' for item in relative_items
    )
    questions = "".join(f"<li>{escape(question)}</li>" for question in call_text["questions"])
    markup = f'''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>МедМаршрут · резервный показ</title>
<style>
:root{{color-scheme:light;--ink:#1f302a;--sage:#2e7158;--line:#d6e0d9;--paper:#f8faf8}}
*{{box-sizing:border-box}}body{{margin:0;background:#e8eee9;color:var(--ink);font:16px/1.5 system-ui,sans-serif}}
main{{max-width:980px;margin:auto;padding:28px 20px 60px}}header{{background:#20332c;color:white;border-radius:20px;padding:32px;margin-bottom:20px}}
h1{{font-size:clamp(2rem,5vw,3.3rem);line-height:1.1;margin:.2em 0}}h2{{margin:0 0 12px;font-size:1.4rem}}h3{{margin:18px 0 8px}}
article{{background:var(--paper);border:1px solid var(--line);border-radius:18px;padding:24px;margin:16px 0;box-shadow:0 8px 26px #1738270a}}
.tag{{display:inline-block;background:#d9ebe0;color:#1b6348;border-radius:999px;padding:4px 11px;font-size:.85rem;font-weight:700}}
ul{{padding-left:22px}}li{{margin:10px 0}}li span{{display:block}}.muted{{color:#53675d}}.note{{border-left:4px solid var(--sage);padding:10px 14px;background:#eef5ef}}
.line{{padding:8px 12px;border-radius:8px;background:#eef4ef;margin:8px 0}}strong{{color:#155a40}}
@media(max-width:600px){{main{{padding:12px}}header,article{{padding:18px;border-radius:14px}}}}
</style></head><body><main><header><span class="tag">Синтетические данные · автономный показ</span>
<h1>МедМаршрут</h1><p>Три сохранённых результата лабораторного ИИ. Страница работает без Cloud.ru и не отправляет запросов.</p></header>
<article data-scenario="exact"><span class="tag">01 · Точные сроки</span><h2>Несколько назначений</h2>
<p>Сохранённый ответ SHOW-02: модель выделила два назначения и точные даты из учебного заключения.</p><ul>{exact_html}</ul>
<p class="note">Это черновик извлечения. Сотрудник сверяет цитаты и полный список назначений перед маршрутом.</p></article>
<article data-scenario="relative"><span class="tag">02 · Относительный срок</span><h2>Календарный расчёт сервера</h2>
<p>Сохранённый результат SHOW-03: модель выделила назначение и цитату. Сервер вычислил срок от документированной даты учебного заключения.</p>
<ul>{relative_html}</ul><p class="note">Расчёт помечен как требующий проверки; это не подтверждённая дата записи.</p></article>
<article data-scenario="missed"><span class="tag">03 · Неявка</span><h2>Повторный звонок</h2>
<p>Сохранённый ответ SHOW-12 после ручной проверки смысла. Готовые реплики администратора для пациента:</p>
<div class="line"><strong>Начало:</strong> {escape(call_text["opening"])}</div><h3>Уточнить</h3><ul>{questions}</ul>
<div class="line"><strong>Предложение:</strong> {escape(call_text["offer"])}</div>
<div class="line"><strong>Завершение:</strong> {escape(call_text["closing"])}</div>
<p class="note">Свободный слот и запись не подтверждены. При недоступности ИИ в рабочем интерфейсе остаётся безопасный шаблон звонка.</p></article>
<p class="muted">Источники: сохранённые синтетические прогоны SHOW-02, SHOW-03 и SHOW-12. Это ознакомительный материал, не медицинские рекомендации и не действующая карта пациента.</p>
</main></body></html>'''
    output = ROOT / "frontend" / "public" / "exhibition-demo.html"
    output.parent.mkdir(exist_ok=True)
    output.write_text(markup + "\n", encoding="utf-8")
    print(f"Built {output.relative_to(ROOT)} from three frozen synthetic results")


if __name__ == "__main__":
    main()
