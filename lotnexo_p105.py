"""Isolated mobile intake and private P095 result viewer."""

import argparse
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import hmac
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import shutil
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo
from zoneinfo import ZoneInfo

from flask import Flask, abort, jsonify, redirect, render_template_string, request, send_file, url_for
from PIL import Image

from commercial_evidence import ResearchCache, audit, independent_score
from hold_package import FILE_LIMIT
from listing_review import evidence_value
from lotnexo_managed_transport import REPO
from owner_photo_trial import MAX_FRAMES, verified_inputs
from s1_acceptance import durable_report
from p106_storage import ARCHIVE_LIMIT, CASE_LIMIT, StorageUnavailable


REVISION = 'a7214462f7ec74107f69cb4aa7e34c995f81abb3'
FIELD_LABELS = {
    'type': 'Тип предмета', 'brand': 'Бренд', 'model': 'Модель', 'manufacturer': 'Виробник', 'material': 'Матеріал',
    'country': 'Країна', 'period': 'Період', 'condition': 'Стан', 'defect': 'Дефекти',
    'length_cm': 'Довжина, см', 'width_cm': 'Ширина, см', 'height_cm': 'Висота, см',
    'weight_kg': 'Вага, кг',
}


PAGE = """<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LOTNEXO · тестове приймання</title><style>
body{font:18px system-ui,sans-serif;margin:0 auto;max-width:44rem;padding:1rem;background:#f6f7f3;color:#18241c}
figure{margin:0}img{max-width:7rem;max-height:7rem;object-fit:contain} .photos{display:flex;flex-wrap:wrap;gap:.5rem} form,section{background:white;padding:1rem;margin-bottom:1rem;border-radius:.8rem}label{display:block;margin:.8rem 0}
input,button{font:inherit;max-width:100%}button{padding:.65rem;background:#184533;color:white;border:0;border-radius:.35rem}
ul,dl{padding-left:1.3rem}dd{margin:0 0 .45rem}.status{font-weight:700}a{color:#184533;overflow-wrap:anywhere}
button,input{min-height:48px}button{margin:.25rem 0}
progress{width:100%;height:1.15rem}
.photos button{display:grid;justify-items:center;gap:.25rem;padding:.35rem}
.photos button[aria-pressed=true]{outline:3px solid #318658;outline-offset:2px}
.backup-link{display:inline-block;padding:.7rem;background:#184533;color:white;border-radius:.35rem}
.photos form.cover{padding:0;margin:0}.photos img{width:5.5rem;height:5.5rem}
@media(max-width:420px){body{padding:.65rem}section,form{padding:.8rem}}
</style>
{% if owner_session %}
<meta name="csrf-token" content="{{ csrf_token }}">
<form method="post" action="{{ url_for('owner_logout') }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}<button>Вийти</button></form>
{% endif %}
<h1>LOTNEXO</h1>
{% if not case %}{% if uploads %}
<section><h2>Новий лот</h2>
<label for="p107-files">Виберіть від 1 до {{ upload_limit }} оригіналів</label>
<input id="p107-files" data-limit="{{ upload_limit }}" type="file" accept="image/jpeg,image/png,image/webp" multiple>
<div id="p107-photos" class="photos"></div>
<label for="p107-progress">Завантаження <output id="p107-percent">0%</output></label>
<progress id="p107-progress" max="100" value="0"></progress>
<p id="p107-status" role="status">Номер лота призначається автоматично.</p>
<button id="p107-start" type="button">Завантажити фото</button>
<button id="p107-cancel" type="button" hidden>Скасувати незавершене завантаження</button>
<noscript>Для поетапного завантаження ввімкніть JavaScript у браузері.</noscript>
</section><script defer src="{{ url_for('p107_script') }}"></script>
{% else %}<form method="post" enctype="multipart/form-data">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<label>Лот <input name="lot" required placeholder="LOT-004" pattern="LOT-[0-9]{3,8}"></label>
<label>Оригінали фото <input required type="file" name="photos" accept="image/jpeg,image/png,image/webp" multiple></label>
<label>Номер головного фото <input type="number" name="main_photo" min="1" max="24" value="1" required></label>
<button>Зберегти картку</button></form>{% endif %}
<section><h2>Збережені картки</h2>
{% if cases %}<a class="backup-link" href="{{ url_for('backup_all') }}">Резервна копія всіх лотів</a>{% endif %}
{% for item in cases %}<p><a href="{{ url_for('display', case_id=item.id) }}">{{ item.lot }}</a></p>{% else %}<p>Карток ще немає.</p>{% endfor %}
{% if next_case %}<p><a href="{{ url_for('home', after=next_case) }}">Наступні картки</a></p>{% endif %}
</section>{% else %}
<p><a href="{{ url_for('home') }}">Приймання фото</a> · <a href="{{ url_for('download', case_id=case.id) }}">Фотоархів</a> ·
<a href="{{ url_for('card_json', case_id=case.id) }}">Картка JSON</a></p>
<section><h2>{{ case.lot }}</h2>
<p>{{ 'HOLD · цілісність підтверджено' if local_validation else 'HOLD · оригінали збережено' }}</p>
<form method="post" action="{{ url_for('validate_local', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<button>Перевірити HOLD безкоштовно</button></form>
<p>Аналіз {{ '· результат захищеного процесора' if result else '· очікує підтвердженого результату' }}</p>
<p>Витрати цього тесту $0{% if result and result.cost_usd is defined %} · історичні витрати ${{ result.cost_usd }}{% endif %}</p>
<p class="status">{{ result.status if result else 'REVIEW · очікує доказів' }}</p>
<p>{{ case.photo_order|length }} фото · Головне фото №{{ case.main_photo }} · Порядок {{ case.photo_order|join(', ') }}</p>
<div class="photos">{% for index in case.photo_order %}{% if uploads %}
<form class="cover" method="post" action="{{ url_for('selection', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<input type="hidden" name="order" value="{{ case.photo_order|join(',') }}">
<button name="main_photo" value="{{ index }}" aria-pressed="{{ 'true' if index == case.main_photo else 'false' }}">
{% set thumb = url_for('photo', case_id=case.id, index=index, thumbnail=1) %}
{% if permanent_queue %}
<img data-thumb-src="{{ thumb }}" decoding="async" alt="">
<noscript><img loading="lazy" src="{{ thumb }}" alt=""></noscript>
{% else %}<img loading="lazy" src="{{ thumb }}" alt="">{% endif %}
<span>№{{ index }}{% if index == case.main_photo %} · головне{% endif %}</span></button>
{% if permanent_queue %}<a href="{{ url_for('photo', case_id=case.id, index=index) }}" aria-label="Відкрити оригінал фото №{{ index }}" data-hold-original>Оригінал</a>{% endif %}</form>
{% else %}<figure><img loading="lazy" src="{{ url_for('photo', case_id=case.id, index=index) }}" alt="Фото {{ index }}"><figcaption>№{{ index }}</figcaption></figure>{% endif %}{% endfor %}</div>
<form method="post" action="{{ url_for('selection', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<label>Порядок фото <input name="order" value="{{ case.photo_order|join(',') }}" required></label>
<label>Головне фото <input type="number" name="main_photo" min="1" max="{{ case.photo_order|length }}" value="{{ case.main_photo }}" required></label>
<button>Зберегти порядок</button></form>
{% if receipt %}<p>P095 підтвердив цілісність оригіналів у нульовому режимі.</p>{% endif %}
{% if not permanent_queue and not result %}<p>Фото збережено. Комерційні поля очікують підтвердженого аналізу.</p>{% endif %}
{% if analysis %}
<h3>Відбір фото та аналіз</h3>
{% if analysis.get('recommended_main') and analysis.recommended_main != case.main_photo %}
<p>Рекомендоване головне фото №{{ analysis.recommended_main }}. Поточний вибір збережено.</p>
{% endif %}
{% if not permanent_queue %}<label for="analysis-progress">Етап {{ 3 if result else (2 if receipt else 1) }} з 3</label>
<progress id="analysis-progress" max="3" value="{{ 3 if result else (2 if receipt else 1) }}"></progress>
<p>{{ 'Звіт збережено' if result else ('Цілісність пакета перевірено · очікує комерційного аналізу' if receipt
     else 'Пакет підготовлено · очікує підписаного дозволу') }}</p>{% endif %}
{% if ebay_order %}<p>Фото для eBay: {{ ebay_order|join(', ') }}</p>
{% if ebay_order[0] != case.main_photo %}<p>Для eBay першим стане фото №{{ ebay_order[0] }}. Головне фото в HOLD збережено.</p>{% endif %}
<a href="{{ url_for('ebay_photos', case_id=case.id) }}">Завантажити фото для eBay</a>
{% else %}<p>Виберіть головне фото без технічних деталей і дублікатів.</p>{% endif %}
<p>Кадри для процесора: {{ analysis.worker|join(', ') }}</p>
{% if analysis.omitted_from_worker %}<details><summary>Поза цим пакетом аналізу</summary>{{ analysis.omitted_from_worker|join(', ') }}</details>{% endif %}
{% if analysis.technical %}<p>Технічні кадри: {{ analysis.technical|join(', ') }}</p>{% endif %}
{% if analysis.duplicates %}<p>Точні дублікати: {{ analysis.duplicates|join(', ') }}</p>{% endif %}
{% if analysis.review %}<p>Потребують перевірки: {{ analysis.review|join(', ') }}</p>{% endif %}
<a href="{{ url_for('analysis_archive', case_id=case.id) }}">Завантажити пакет для захищеного аналізу</a>
{% if not permanent_queue %}<p>Для запуску потрібен чинний підписаний дозвіл на цей пакет.</p>{% endif %}
{% elif photo_analysis_enabled and permanent_queue %}
<a href="{{ url_for('ebay_photos', case_id=case.id) }}">Відібрати й завантажити фото для eBay</a>
{% endif %}
</section><section id="commercial-card"{% if permanent_queue %} data-status-url="{{ url_for('analysis_status', case_id=case.id) }}"{% endif %}><h2>Картка товару</h2>
{% if bridge_paid_status %}
<p role="status">{{ {'STAGED':'Погоджений аналіз очікує GitHub.',
'IN_FLIGHT':'Платний запит допущено. Якщо квитанція затримується, потрібна звірка витрат.',
'RECEIVED':'Відповідь збережено. Звіряємо витрати.',
'BILLED_REVIEW':'Витрати звірено. Результат потребує перевірки.',
'RESULT_READY':'Результат збережено. Триває імпорт.',
'IMPORTED':'Платний аналіз збережено в картці.'}.get(bridge_paid_status, 'Потрібна перевірка') }}</p>
{% endif %}
<form {% if permanent_queue %}id="analysis-submit" {% endif %}method="post" action="{{ url_for('analyse_card', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<button>Аналіз товару</button><small>{{ 'Межі платного аналізу задає власник' if permanent_paid else 'Безкоштовний режим · ліміт $0' }}</small></form>
{% if permanent_paid %}
<details><summary>Дозвіл на платний аналіз</summary>
<form method="post" action="{{ url_for('analysis_authorization', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<label>На лот, USD <input name="lot" inputmode="decimal" required></label>
<label>На день, USD <input name="day" inputmode="decimal" required></label>
<label>На місяць, USD <input name="month" inputmode="decimal" required></label>
<button name="action" value="authorize">Погодити ці ліміти</button></form>
<form method="post" action="{{ url_for('analysis_authorization', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<button name="action" value="revoke">Відкликати дозвіл</button></form></details>
{% endif %}
{% if owner_session and permanent_queue and photo_analysis_enabled %}
<form id="hybrid-submit" method="post" action="{{ url_for('hybrid_preflight', case_id=case.id) }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="hold_sha256" value="{{ case.archive_sha256 }}">
<details><summary>Уточнити ролі фотографій</summary>
{% for index in range(1, case.photo_sha256|length + 1) %}
<label>Фото №{{ index }}
<select name="role_{{ index }}"><option value="">Автоматично</option>
{% for value, name in hybrid_roles.items() %}<option value="{{ value }}">{{ name }}</option>{% endfor %}
</select></label>
{% endfor %}</details>
{% if github_count_enabled %}<p><a href="{{ url_for('github_latest_count', case_id=case.id) }}">Відкрити наявну квитанцію P109</a></p>{% endif %}
<button>Підготувати пакет P109 · $0</button>
{% if case.lot == 'LOT-001' and case.photo_sha256|length == 18 and case.main_photo == 18 %}
<button name="reviewed_roles" value="lot001">Підготувати з уточненням · №1 ваги, №18 товар</button>
{% endif %}
<p id="hybrid-status" role="status"></p><progress id="hybrid-progress" aria-label="Підготовка пакета P109" hidden></progress></form>
{% endif %}
{% if permanent_queue %}
<p id="queue-status" role="status" data-status="{{ queue_status.status if queue_status else '' }}">{{ queue_labels.get(queue_status.status, 'Потрібна перевірка') if queue_status else 'Готово до аналізу' }}</p>
<progress id="queue-progress" aria-label="Прогрес аналізу" max="3" {% if not queue_status or queue_status.status not in ('PREPARING', 'IN_FLIGHT') %}value="{{ 3 if queue_status and queue_status.status == 'IMPORTED' else (1 if queue_status and queue_status.status == 'QUEUED' else 0) }}"{% endif %}></progress>
<script defer src="{{ url_for('analysis_script') }}"></script>
{% endif %}
<div data-analysis-result>
{% if permanent_queue and result %}
<details><summary>Перевірка категорії та полів eBay</summary>
<form method="post" action="{{ url_for('verify_ebay_metadata', case_id=case.id) }}">
{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
{% set checked = (result.commercial or {}).get('ebay_metadata') or {} %}
<label>ID листової категорії <input name="category_id" list="ebay-category-candidates" inputmode="numeric" pattern="[1-9][0-9]{0,11}" placeholder="Автоматично" value="{{ checked.get('category_id','') }}"></label>
<datalist id="ebay-category-candidates">
{% for candidate in ((result.commercial or {}).get('category') or {}).get('candidates', []) %}
<option value="{{ candidate.id }}">{{ candidate.name }}</option>
{% endfor %}
</datalist>
{% if checked.get('condition_choices') %}
<label>Стан за правилами eBay <select name="condition_id"><option value="">Потребує підтвердження</option>
{% for identifier, name in checked.condition_choices.items() %}<option value="{{ identifier }}" {% if checked.condition_id == identifier %}selected{% endif %}>{{ name or identifier }}</option>{% endfor %}
</select></label>{% endif %}
{% if github_count_enabled %}<label><input type="checkbox" name="ebay_image" value="1"> Додати головне фото до пошуку eBay</label>{% endif %}
<button>Звірити з eBay</button>
{% if checked.get('condition_descriptors_pending') %}<p>Потрібно підтвердити додаткові характеристики стану.</p>{% endif %}
{% if checked.get('missing_required') %}<p>Потрібно підтвердити {{ checked.missing_required|join(', ') }}</p>{% endif %}
</form></details>
{% endif %}
{% if permanent_queue and result %}
<p><a class="backup-link" href="{{ url_for('ebay_draft_archive', case_id=case.id) }}">Завантажити чернетку eBay</a></p>
{% if ebay_readiness %}
<details><summary>Готовність чернетки eBay · {{ ebay_readiness.completeness.passed_checks }}/{{ ebay_readiness.completeness.total_checks }}</summary>
{% if ebay_readiness.status == 'BLOCK' %}<p>Підготовку оголошення заблоковано правилами продажу.</p>{% endif %}
{% if ebay_readiness.blockers %}
<ul>{% for key in ebay_readiness.blockers %}<li>{{ 'Порядок і придатність фотографій ще не звірено.' if key == 'photos' and not analysis else ebay_blocker_labels[key] }}</li>{% endfor %}</ul>
{% endif %}
{% if ebay_readiness.missing_required_item_specifics %}<p>Обов’язкові атрибути: {{ ebay_readiness.missing_required_item_specifics|join(', ') }}</p>{% endif %}
</details>
{% endif %}
{% endif %}
{% if permanent_queue and result %}
{% set photo_audit = (result.get('research') or {}).get('photo_audit') or {} %}
{% if photo_audit.get('ocr_available') is sameas false %}
<p>Розпізнавання написів недоступне на сервері. Штрихкоди та інші докази перевіряються окремо.</p>
{% elif photo_audit.get('ocr_attempts') %}
<p>Написи прочитано на {{ photo_audit.get('frames_with_ocr', 0) }} кадрах із {{ photo_audit.ocr_attempts }} перевірених OCR.{% if photo_audit.ocr_failures %} Не вдалося обробити {{ photo_audit.ocr_failures }} кадрів.{% endif %}</p>
{% endif %}
{% set catalogue = (result.get('research') or {}).get('catalogue_fallback') or {} %}
{% if catalogue.get('status') == 'NO_VERIFIED_QUERY' %}<p>Недостатньо доказів для точного пошуку в каталогах. Можна підготувати пакет P109 з цих самих фотографій.</p>
{% elif catalogue.get('status', '') in ('OFFLINE', 'UNAVAILABLE', 'RESPONSE_TOO_LARGE') or catalogue.get('status', '').startswith('HTTP_') %}<p>Джерело каталогів не відповіло. Характеристики без підтвердження залишено відкритими.</p>{% endif %}
{% endif %}
{% if result and (result.get('research') or {}).get('catalogue_photo_leads') %}
<details><summary>Збіги маркувань у каталогах</summary>
{% for lead in result.research.catalogue_photo_leads %}<p>{{ lead.reference.brand }} {{ lead.reference.model }} · потрібна перевірка · <a href="{{ lead.reference.source }}">Каталог виробника</a></p>{% endfor %}</details>
{% endif %}
{% if result and (result.get('research') or {}).get('marking_review') %}
<details><summary>Маркування для перевірки</summary>
{% for lead in result.research.marking_review %}<p>{{ lead.text }} · фото №{{ lead.photos|join(', ') }} · результат OCR</p>{% endfor %}
</details>{% endif %}
{% if not permanent_queue and result and (result.get('research') or {}).get('economy_fallback') %}
<p>Для повнішого розпізнавання потрібен підрахунок токенів і окреме погодження економного аналізу до $0,04.</p>{% endif %}
{% if result and result.get('p113_status') %}<p>{{ result.p113_status }}</p>{% endif %}
{% if result and result.fields.get('item_count') %}<p>Предметів у комплекті: {{ result.fields.item_count }}{% if result.fields.get('item_numbers') %} · №{{ result.fields.item_numbers|join(', ') }}{% endif %}</p>{% endif %}
{% if result and result.fields.get('inventory') %}<ul>{% for part in result.fields.inventory %}<li>{{ part.label }} × {{ part.quantity }}</li>{% endfor %}</ul>{% endif %}
</div>
<details><summary>Редагування та розрахунок</summary>
<form method="post" action="{{ url_for('analyse_card', case_id=case.id) }}">{% if owner_session %}<input type="hidden" name="csrf_token" value="{{ csrf_token }}">{% endif %}
<input type="hidden" name="manual" value="1">
{% for key, label in manual_labels.items() %}
<label>{{ label }} <input inputmode="{{ 'text' if key in labels else 'decimal' }}" name="{{ key }}" value="{{ (result.get('owner_inputs', {}).get(key, '') if key not in labels else result.get('owner_fields', {}).get(key, '')) if result else '' }}"></label>
{% endfor %}<button>Зберегти та перерахувати</button></form>
</details><div data-analysis-result><dl>
{% for field, label in labels.items() %}<dt>{{ label }}</dt>
{% set manual_value = result.get('owner_fields', {}).get(field) if result else none %}
{% set value = (manual_value or result.fields.get(field)) if result else none %}
{% set estimate = (result.get('estimates') or {}).get(field) if result else none %}
<dd>{% if value is iterable and value is not string %}{{ value | join(' · ') }}{% else %}{% if value is not none %}{{ value }}{% elif estimate %}{{ estimate.value }} · {{ {'PHOTO_ESTIMATE': 'оцінка за фото', 'CATALOGUE_ESTIMATE': 'оцінка за каталогом', 'ANALOGUE_ESTIMATE': 'оцінка за аналогами'}.get(estimate.status,'оцінка') }}{% if estimate.photos %} · фото №{{ estimate.photos|join(', ') }}{% endif %}{% if estimate.source %} <a href="{{ estimate.source }}">Джерело</a>{% endif %}{% else %}Потребує підтвердження{% endif %}{% endif %}
{% if result and result.field_assessment is defined %}
{% set proof = result.field_assessment.get(field, {}) %}
<small>{{ 'Внесено власником' if manual_value else {'DIRECT_EVIDENCE': 'Прямий доказ', 'DOCUMENTED_REFERENCE': 'Документальне джерело'}.get(proof.get('status'), 'Потрібна перевірка') }}</small>
{% for source in proof.get('sources', []) %}<a href="{{ source }}">Джерело {{ loop.index }}</a> {% endfor %}
{% endif %}</dd>{% endfor %}
</dl><p>SEO: {{ (result.seo or {}).get('title') if result and result.seo else 'Потребує підтвердження' }}</p>
{% if result and result.recognition_evidence is defined and result.recognition_evidence %}
<details><summary>Спостереження розпізнавання та докази</summary>
{% for field, entries in result.recognition_evidence.items() %}
{% for entry in entries %}
<p>{{ labels.get(field, field) }} · {{ entry.value }}{% if entry.photos %} · фото №{{ entry.photos|join(', ') }}{% endif %}</p>
{% endfor %}
{% endfor %}
</details>{% endif %}
{% if result and result.measurement_references is defined %}
{% set references = result.measurement_references %}
{% if references.catalogue or references.analogs %}
<details><summary>Довідкові розміри та вага</summary>
{% for field, row in references.catalogue.items() %}
<p>{{ labels[field] }}: {{ row.value }} · <a href="{{ row.source }}">Каталог моделі</a></p>
{% endfor %}
{% for field, row in references.analogs.items() %}
<p>{{ labels[field] }}: {{ row.low }}–{{ row.high }} · аналоги, потрібна перевірка</p>
{% endfor %}</details>{% endif %}{% endif %}
{% if result and result.research is defined and result.research.get('verified_analogues', {}).get('measurements') %}
<details><summary>Підтверджені аналоги · довідкові виміри</summary>
{% for field, row in result.research.verified_analogues.measurements.items() %}
<p>{{ labels[field] }}: {{ row.low }}–{{ row.high }}</p>
{% endfor %}</details>{% endif %}
{% if result and result.seo and result.seo.get('description') %}<p>{{ result.seo.description }}</p>{% endif %}
{% if result and result.seo and result.seo.get('item_specifics') %}
<details><summary>Item Specifics eBay</summary><dl>{% for name, value in result.seo.item_specifics.items() %}
<dt>{{ name }}</dt><dd>{{ value }}</dd>{% endfor %}</dl></details>{% endif %}
{% for label, key in commercial %}{% set item = (result.commercial.get(key) or {}) if result else {} %}
<p>{{ label }}: {{ status_label(item.get('status')) }}{% if item.get('category_id') %} · №{{ item.category_id }}{% endif %}
{% if key == 'category' %}{% for candidate in item.get('candidates', []) %}{% if candidate.get('name') %}<br>{{ candidate.name }} · №{{ candidate.id }}{% endif %}{% endfor %}{% endif %}
{% if key == 'shipping' and item.get('packed_weight_basis') == 'ASSUMED_500_G' %} · 500 г (розрахункова вага посилки){% endif %}
{% if key == 'shipping' and item.get('base_usd') is not none %} · тариф відправлення $ {{ item.base_usd }}{% endif %}
{% if key == 'shipping' and item.get('conditional_postage_usd') is not none %} · орієнтир $ {{ item.conditional_postage_usd }} (за умови відповідності правилам перевізника){% endif %}
{% if key == 'shipping' and item.get('tariff_source') %} <a href="{{ item.tariff_source }}">Тариф перевізника</a>{% endif %}
{% if key == 'shipping' and item.get('source_verification') == 'LIVE_TABLE_MATCH' %} · базові ставки звірено з офіційною таблицею{% endif %}
{% if key == 'shipping' and item.get('source_verification') in ('RATE_REVIEW', 'SOURCE_UNAVAILABLE') %} · актуальність тарифу потребує перевірки{% endif %}
{% if key == 'customs' %} <a href="https://zakon.rada.gov.ua/laws/show/2697-20">Митний тариф України</a>{% for candidate in item.get('candidates', []) %} · {{ candidate.system }} {{ candidate.code }} (потребує перевірки) <a href="{{ candidate.url }}">Джерело</a>{% endfor %}{% endif %}
{% if item.get('price') is not none and item.get('price') is defined %} · {{ item.price }} {{ item.get('currency', '') }}{% endif %}</p>{% endfor %}
{% if result %}
{% set market = result.commercial.get('market_comparison') or {} %}
{% for region, label in [('US', 'США'), ('UA', 'Україна')] %}{% set market_row = market.get(region) or {} %}
{% if market_row.get('price') is not none %}<p>{{ label }} · {{ market_row.price }} {{ market_row.get('currency', '') }}</p>
{% for sale in market_row.get('sales', []) %}{% if sale.get('url') %}<a href="{{ sale.url }}">Продаж {{ loop.index }}</a> {% endif %}{% endfor %}
{% endif %}{% endfor %}
{% if browse_evidence and browse_evidence.offers %}
<details><summary>Активні пропозиції eBay</summary>
{% if browse_evidence.status == 'STALE' %}<p>Звірка старша за 24 години.</p>{% endif %}
{% for offer in browse_evidence.offers %}
<p><a href="{{ offer.url }}">{{ offer.title }}</a> · {{ offer.price }} USD · ціна пропозиції</p>
{% endfor %}</details>{% endif %}
{% for offer in market.get('observed_asking', []) %}
<p><a href="{{ offer.url }}">{{ offer.title }}</a> · {{ offer.price }} {{ offer.currency }} · ціна оголошення, зіставність потребує перевірки</p>
{% endfor %}
{% for region, estimate in market.get('active_asking', {}).items() %}
{% if estimate.get('price') is not none %}<p>{{ 'США' if region == 'US' else 'Україна' }} · попередня оцінка за {{ estimate.count }} активними оголошеннями: {{ estimate.price }} {{ estimate.currency }} · низька достовірність.</p>
{% for source in estimate.sources %}<a href="{{ source }}">Оголошення {{ loop.index }}</a> {% endfor %}
{% endif %}{% endfor %}
{% for region, projection in (result.commercial.get('profit') or {}).get('markets', {}).items() %}
<p>{{ 'США' if region == 'us' else 'Україна' }} · чистий прибуток {{ projection.net }} грн{% if projection.fees is defined %} · комісії {{ projection.fees }} грн{% endif %}</p>
{% endfor %}
{% endif %}
{% if result and result.manufacturer_reference.source %}<p><a href="{{ result.manufacturer_reference.source }}">Документація виробника</a></p>{% endif %}
{% if result and result.leads %}<h3>Джерела для подальшої перевірки</h3><ul>{% for url in result.leads %}<li><a href="{{ url }}">{{ url }}</a></li>{% endfor %}</ul>{% endif %}
</div></section>{% endif %}
{% if uploads or permanent_queue %}<script defer src="{{ url_for('lotnexo_brand_script') }}"></script>{% endif %}</html>"""


EBAY_BRIDGE_PAGE = """<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Звірка eBay</title>
{% if status == 'COUNT_PENDING' %}<script defer src="{{ url_for('github_receipt_script') }}"></script>{% endif %}
<main data-count-state="{{ status }}"><h1>Звірка eBay</h1><p role="status">{{ message }}</p>
{% if analogues %}<h2>Зіставлені пропозиції eBay</h2>
{% for offer in analogues %}<p><a href="{{ offer.url }}">{{ offer.title }}</a> · {{ offer.price }} USD · активна пропозиція
{% if 'image' in offer.channels %} · знайдено за фото{% endif %}{% if 'text' in offer.channels %} · знайдено за текстом{% endif %}</p>
{% if offer.quantity_match == 'CONFLICT' %}<p>Кількість в оголошенні не збігається.</p>{% endif %}
{% if offer.conflicts %}<p>Потребують звірки: {{ offer.conflicts|join(', ') }}.</p>{% endif %}
{% if offer.specifics %}<details><summary>Характеристики за даними продавця</summary><ul>
{% for row in offer.specifics %}<li>{{ row.name }} · {{ row.value }}</li>{% endfor %}</ul></details>{% endif %}
{% endfor %}{% endif %}
{% if image_browse %}<p>eBay · пошук за фото · {{ image_browse.status }}</p>
{% for offer in (image_browse.offers if not analogues else []) %}<p><a href="{{ offer.url }}">{{ offer.title }}</a> · {{ offer.price }} USD · кандидат за фото і назвою{% if offer.text_match %} · знайдено обома способами{% endif %}{% if offer.matched_features %} · збіг у назві: {{ offer.matched_features|join(', ') }}{% endif %}</p>
{% if offer.specifics %}<details><summary>Характеристики аналога за оголошенням</summary><ul>{% for row in offer.specifics %}<li>{{ row.name }} · {{ row.value }}</li>{% endfor %}</ul></details>{% endif %}
{% endfor %}{% endif %}
{% if browse %}<p>eBay Browse · {{ browse.status }}</p>
{% for offer in (browse.offers if not analogues else []) %}<p><a href="{{ offer.url }}">{{ offer.title }}</a> · {{ offer.price }} USD · активна пропозиція{% if offer.matched_features %} · збіг у назві: {{ offer.matched_features|join(', ') }}{% endif %}</p>{% endfor %}{% endif %}
{% if candidates %}<ul>{% for row in candidates %}<li>{{ row.name }} · №{{ row.id }}</li>{% endfor %}</ul>{% endif %}
<a href="{{ url_for('display', case_id=case_id) }}">Повернутися до картки</a></main></html>"""


HYBRID_RECEIPT = '''<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{% if receipt.status == "COUNT_PENDING" %}<script defer src="{{ url_for('github_receipt_script') }}"></script>{% endif %}
<title>Квитанція P109 · {{ receipt.lot }}</title>
<style>body{font:18px system-ui;margin:1rem auto;max-width:42rem;padding:1rem;color:#19261e;background:#f6f7f3}
dd{margin:0 0 .75rem} code{overflow-wrap:anywhere} a{color:#184533}</style>
<a href="{{ url_for('display', case_id=case_id) }}">Повернутися до картки</a>
<main data-count-state="{{ receipt.status }}"><h1>Квитанція P109 · {{ receipt.lot }}</h1>
<p>{{ {'COUNT_AND_OWNER_APPROVAL_REQUIRED':'Пакет готовий. Потрібно підключити безкоштовний підрахунок.',
'OWNER_APPROVAL_REQUIRED':'Підрахунок завершено. Для аналізу потрібне окреме погодження.',
'OVER_TARGET':'Розрахунок перевищує ціль $0,04. Потрібно скоригувати пакет.',
'RATE_UNVERIFIED':'Потрібна актуальна перевірка офіційного тарифу.',
'COUNTED_RATE_UNVERIFIED':'Токени підраховано. Для розрахунку вартості потрібен перевірений тариф.',
'COUNT_UNAVAILABLE':'Підрахунок тимчасово недоступний.',
'COUNT_PENDING': ('Провайдер підраховує токени.' if receipt.get('bridge_diagnostic', {}).get('runner_phase') == 'COUNT'
                  else ('GitHub отримує пакет.' if receipt.get('bridge_state') == 'CLAIMED'
                        else 'Очікуємо на запуск GitHub.'))}[receipt.status] }}</p>
{% if receipt.bridge_diagnostic %}
<p>GitHub · {{ {'REF':'перевірка гілки', 'REF_UNVERIFIED':'гілку не підтверджено',
'PREPARED':'пакет підготовлено', 'DISPATCH':'запуск workflow', 'DISPATCH_UNCONFIRMED':'результат запуску невизначений'}.get(receipt.bridge_diagnostic.phase) }}
{% if receipt.bridge_diagnostic.http %} · HTTP {{ receipt.bridge_diagnostic.http }}{% endif %}</p>
{% for field, label in [('stage_ms','Підготовка передачі'),('claim_ms','Отримання пакета'),('provider_ms','Підрахунок')] %}
{% if receipt.bridge_diagnostic.get(field) is not none %}<p>{{ label }} · {{ receipt.bridge_diagnostic[field] }} мс</p>{% endif %}
{% endfor %}
{% endif %}
<dl><dt>Оригінальні фото</dt><dd>{{ receipt.hold_photos }}</dd>
<dt>Відібрані фото</dt><dd>{{ receipt.source_indices|length }} · {{ receipt.candidate_bytes }} байт</dd>
{% if receipt.prepare_ms is defined %}<dt>Відбір і формування пакета</dt><dd>{{ receipt.prepare_ms }} мс</dd>{% endif %}
<dt>Вхідні токени</dt><dd>{{ receipt.input_tokens if receipt.input_tokens is not none else 'Очікується підрахунок' }}</dd>
<dt>Ліміт вихідних токенів</dt><dd>{{ receipt.output_limit }}</dd>
<dt>Максимальна вартість аналізу</dt><dd>{{ '$' ~ receipt.maximum_usd if receipt.maximum_usd is defined else 'Очікується точний розрахунок' }}</dd>
<dt>Платні запити</dt><dd>0 · кошти не резервувалися</dd></dl>
{% if receipt.rate is defined %}<p>Тариф за мільйон токенів · вхід ${{ receipt.rate.input_per_million_usd }},
вихід ${{ receipt.rate.output_per_million_usd }}. <a href="{{ receipt.rate.source }}">Офіційний тариф</a></p>{% endif %}
<h2>Відбір кадрів</h2><ol>{% for index in receipt.source_indices %}
<li>Фото №{{ index }} · {{ roles.get(receipt.source_roles[index|string], 'Товар') }}</li>
{% endfor %}</ol>
{% if recovery_job %}
<form method="post" action="{{ url_for('github_recover_count', case_id=case_id, job=recovery_job) }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<button>Відновити безкоштовний підрахунок</button></form>
{% endif %}
{% if paid_quote %}
<form method="post" action="{{ url_for('github_stage_paid', case_id=case_id, quote=paid_quote) }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<button>Запустити погоджений аналіз · до ${{ receipt.maximum_usd }}</button></form>
{% endif %}
<details><summary>Прив’язка до оригіналів</summary>
<dl><dt>SHA-256 HOLD</dt><dd><code>{{ receipt.hold_sha256 }}</code></dd>
<dt>SHA-256 пакета</dt><dd><code>{{ receipt.candidate_sha256 }}</code></dd>
<dt>SHA-256 запиту</dt><dd><code>{{ receipt.payload_sha256 }}</code></dd></dl></details></main></html>'''


def load(path):
    return json.loads(path.read_bytes())


def save_case(root, lot, files, main_photo, *, case_id=None, preserve_order=False, max_frames=MAX_FRAMES, allow_duplicates=False):
    if not re.fullmatch(r'LOT-[0-9]{3,8}', lot) or not 1 <= len(files) <= max_frames:
        raise ValueError(f'Потрібен номер лота та від 1 до {max_frames} фото.')
    if not 1 <= main_photo <= len(files):
        raise ValueError('Номер головного фото поза списком.')
    case_id = case_id or uuid4().hex
    names, originals = [], []
    directory = root / case_id
    with TemporaryDirectory(dir=root, prefix='.intake-') as tmp:
        pending = Path(tmp) / case_id
        pending.mkdir(mode=0o700)
        archive = pending / 'originals.zip'
        with ZipFile(archive, 'x', compression=ZIP_STORED) as package:
            for index, upload in enumerate(files, 1):
                raw = upload.read(FILE_LIMIT + 1)
                if not 0 < len(raw) <= FILE_LIMIT:
                    raise ValueError('Кожне фото має бути до 10 МіБ.')
                with Image.open(BytesIO(raw)) as image:
                    extension = {'JPEG': 'jpg', 'MPO': 'jpg', 'PNG': 'png', 'WEBP': 'webp'}.get(image.format)
                    if not extension or image.width * image.height > 64_000_000:
                        raise ValueError('Непідтримуваний формат або розмір фото.')
                    image.verify()
                name = f'photos/{index:02d}.{extension}'
                names.append(name)
                originals.append({'photo': index, 'sha256': sha256(raw).hexdigest()})
                package.writestr(ZipInfo(name), raw)
            if not allow_duplicates and len({row['sha256'] for row in originals}) != len(files):
                raise ValueError('Пакет містить дублікати.')
            package.writestr(ZipInfo('lot.json'), json.dumps({'lot': lot, 'photos': names, 'originals': originals}))
            package.comment = json.dumps({'main_photo': main_photo,
                                          'photo_order': list(range(1, len(files) + 1)) if preserve_order else [main_photo] + [i for i in range(1, len(files) + 1)
                                                                       if i != main_photo]}).encode()
        seal, _ = verified_inputs(archive, max_frames=max_frames)
        durable_report(pending / 'case.json', {'id': case_id, **seal, **json.loads(package.comment)})
        pending.rename(directory)
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return case_id


def case_directory(root, case_id):
    if not re.fullmatch(r'[0-9a-f]{32}', case_id) or not (root / case_id / 'case.json').is_file():
        raise ValueError('Картку не знайдено.')
    return root / case_id


def create_app(root, password, *, preview_origin=None, storage=None, render_origin=None, uploads=None, photo_analysis=None, analysis_queue=None, owner_sessions=None, hybrid_counter=None, github_bridge=None):
    if github_bridge is not None and (owner_sessions is None or hybrid_counter is not None):
        raise ValueError('GitHub count bridge requires owner sessions and a single counter.')
    if preview_origin and not re.fullmatch(r'https://[a-z0-9-]+--[0-9]+--preview\.chatgpt\.site', preview_origin):
        raise ValueError('Потрібна точна адреса приватного Cloud Preview.')
    if not preview_origin and len(password) < 12:
        raise ValueError('LOTNEXO_TEST_PASSWORD має бути окремою фразою від 12 символів.')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError('Потрібен приватний каталог тестових карток.')
    app = Flask(__name__)
    acceptance_boot = uuid4().hex
    app.config['MAX_CONTENT_LENGTH'] = MAX_FRAMES * FILE_LIMIT + 1024 * 1024

    if storage:
        app.config['MAX_CONTENT_LENGTH'] = ARCHIVE_LIMIT + 1024 * 1024
    storage_failed = False

    @app.errorhandler(StorageUnavailable)
    def unavailable(_error):
        nonlocal storage_failed
        if str(_error) == 'P115_STORAGE_BUDGET_LIMIT':
            return 'Досягнуто місячного ліміту читання приватного сховища.', 429
        if str(_error) == 'P115_ORIGINAL_EGRESS_BLOCKED':
            return 'Читання оригіналів зі сховища призупинено через квоту. Доступні закешовані фото.', 429
        storage_failed = True
        return 'Запис не підтверджено. Потрібне відновлення з приватного сховища.', 503

    def save_state(directory, member, data):
        if storage:
            storage.put(directory.name, member, json.dumps(data, ensure_ascii=False).encode())
        try:
            durable_report(directory / member, data)
        except OSError:
            if storage:
                raise StorageUnavailable('P106_LOCAL_CACHE_WRITE_FAILED') from None
            raise

    if analysis_queue is not None:
        from threading import Event

        app.extensions['p115_save_state'] = save_state
        app.extensions['p115_queue_wakeup'] = Event()

    session_check = None
    if owner_sessions is not None:
        if preview_origin or not render_origin or urlsplit(render_origin).scheme != 'https':
            raise ValueError('Owner sessions require a dedicated HTTPS origin.')
        from p115_sessions import install_sessions

        session_check = install_sessions(app, owner_sessions, render_origin, password)

    @app.before_request
    def owner_only():
        if request.endpoint == 'github_count_worker' and github_bridge is not None:
            if not request.is_secure or request.host != urlsplit(render_origin).netloc:
                abort(403)
            return None
        if preview_origin:
            if request.host != urlsplit(preview_origin).netloc:
                abort(403)
            if request.method == 'POST' and request.headers.get('Origin') != preview_origin:
                abort(403)
            return
        if render_origin and not session_check and request.host != urlsplit(render_origin).netloc:
            abort(403)
        if session_check:
            result = session_check()
            if result is not None or request.endpoint in ('owner_login', 'owner_logout', 'p115_favicon'):
                return result
            if storage_failed:
                abort(503)
            return
        auth = request.authorization
        if not auth or auth.type != 'basic' or auth.username != 'owner' or not hmac.compare_digest(
                (auth.password or '').encode(), password.encode()):
            return 'Потрібен доступ власника.', 401, {'WWW-Authenticate': 'Basic realm="LOTNEXO P105"'}
        if storage_failed:
            abort(503)
        if request.method == 'POST' and request.headers.get('Origin') != (render_origin or request.host_url.rstrip('/')):
            abort(403)

    queue_labels = {'QUEUED': 'У черзі', 'PREPARING': 'Перевіряємо фото й джерела',
                    'RESULT_READY': 'Зберігаємо картку', 'IMPORTED': 'Результат збережено',
                    'IN_FLIGHT': 'Аналіз триває', 'RECONCILE': 'Потрібна звірка виконання',
                    'REVIEW': 'Потрібна перевірка'}

    @app.after_request
    def private(response):
        script_policy = " script-src 'self'; connect-src 'self';" if uploads or analysis_queue else ''
        if not (request.endpoint == 'photo' and response.headers.get('Cache-Control') == 'private, no-cache'
                and response.status_code in (200, 304) and 'ETag' in response.headers):
            response.headers['Cache-Control'] = 'no-store'
        response.headers.update({'X-Content-Type-Options': 'nosniff',
                                 'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' blob:; form-action 'self'; frame-ancestors 'none';" + script_policy})
        if render_origin:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        return response

    @app.get('/assets/lotnexo-brand.js')
    def lotnexo_brand_script():
        return send_file(Path(__file__).with_name('lotnexo_brand.js'), mimetype='application/javascript')

    if uploads:
        from p107_upload import register_uploads
        register_uploads(app, uploads)

    @app.errorhandler(413)
    def too_large(_error):
        return 'Запит завеликий. Для фото скористайтеся поетапним завантаженням.', 413

    @app.route('/', methods=['GET', 'POST'])
    def home():
        if request.method == 'POST':
            if uploads:
                abort(405)
            if storage and len(list(root.glob('[0-9a-f]*/case.json'))) >= CASE_LIMIT:
                abort(409, 'Досягнуто ліміт тестових карток.')
            try:
                case_id = save_case(root, request.form.get('lot', '').strip(), request.files.getlist('photos'),
                                    int(request.form.get('main_photo', '0')))
            except (ValueError, OSError, Image.DecompressionBombError) as error:
                return str(error) if isinstance(error, ValueError) else 'Не вдалося прочитати фото.', 400
            if storage:
                directory = root / case_id
                archive = directory / 'originals.zip'
                if archive.stat().st_size > ARCHIVE_LIMIT:
                    shutil.rmtree(directory)
                    abort(413, 'Фотоархів перевищує 24 МіБ.')
                storage.put(case_id, 'originals.zip', archive.read_bytes())
            return redirect(url_for('display', case_id=case_id), code=303)
        after = request.args.get('after', '')
        if after and not re.fullmatch('[a-f0-9]{32}', after):
            abort(400)
        local = {path.parent.name: path for path in root.glob('[0-9a-f]*/case.json')}
        ids = sorted(case for case in local.keys() | (uploads.legacy.keys() if uploads and uploads.lazy else set())
                     if case > after)
        cases = [load(local[case]) if case in local else {'id': case, 'lot': 'Архівний HOLD ' + case[:8]}
                 for case in ids[:24]]
        return render_template_string(PAGE, case=None, cases=cases, uploads=uploads is not None,
                                      next_case=ids[23] if len(ids) > 24 else None,
                                      upload_limit=uploads.max_frames if uploads else MAX_FRAMES)

    def get_case(case_id, *, hydrate=True):
        try:
            if uploads and uploads.lazy:
                uploads.ensure_legacy(case_id)
            directory = case_directory(root, case_id)
            if uploads and uploads.lazy:
                uploads.load_state(case_id)
                if hydrate:
                    uploads.ensure_archive(case_id)
            return directory
        except ValueError:
            abort(404)

    def read_case(directory):
        base = load(directory / 'case.json')
        selection = directory / 'selection.json'
        return base | load(selection) if selection.is_file() else base

    @app.post('/case/<case_id>/selection')
    def selection(case_id):
        directory = get_case(case_id, hydrate=False)
        count = len(load(directory / 'case.json')['photo_sha256'])
        try:
            order = [int(part.strip()) for part in request.form.get('order', '').split(',')]
            main = int(request.form.get('main_photo', ''))
            if sorted(order) != list(range(1, count + 1)) or main not in order:
                raise ValueError
        except ValueError:
            return 'Вкажіть кожен номер фото один раз і виберіть головне фото.', 400
        save_state(directory, 'selection.json',
                       {'main_photo': main, 'photo_order': order if uploads else [main, *(index for index in order if index != main)]})
        return redirect(url_for('display', case_id=case_id), code=303)

    @app.post('/case/<case_id>/validate-local')
    def validate_local(case_id):
        directory = get_case(case_id)
        case = load(directory / 'case.json')
        try:
            verified, _ = verified_inputs(directory / 'originals.zip', max_frames=uploads.max_frames if uploads else MAX_FRAMES)
        except (ValueError, OSError, BadZipFile, Image.DecompressionBombError):
            (directory / 'local-validation.json').unlink(missing_ok=True)
            abort(409, 'Цілісність архіву не підтверджено.')
        if any(case.get(key) != verified[key] for key in ('lot', 'archive_sha256', 'photo_sha256')):
            (directory / 'local-validation.json').unlink(missing_ok=True)
            abort(409, 'Архів не відповідає картці.')
        save_state(directory, 'local-validation.json', {'archive_sha256': verified['archive_sha256']})
        return redirect(url_for('display', case_id=case_id), code=303)

    @app.get('/case/<case_id>/photo/<int:index>')
    def photo(case_id, index):
        thumbnail = uploads and request.args.get('thumbnail') == '1'
        if (thumbnail and uploads.lazy and case_id in uploads.legacy
                and not (root / case_id / 'case.json').is_file()):
            from p107_upload import unavailable_thumbnail

            return unavailable_thumbnail()
        if uploads and uploads.lazy and case_id in uploads.completed:
            directory = case_directory(root, case_id)
        else:
            directory = get_case(case_id, hydrate=False)
        if thumbnail:
            from p107_upload import thumbnail_response

            def local_photo(path, slot):
                return uploads.photo_bytes(path, slot, allow_remote=False)

            return thumbnail_response(directory, index, local_photo if uploads.lazy else None)
        if uploads and uploads.lazy:
            from p107_upload import cache_thumbnail

            hashes = load(directory / 'case.json')['photo_sha256']
            if not 1 <= index <= len(hashes):
                abort(404)
            digest = hashes[index - 1]
            etag = 'original-v1-' + digest
            if request.if_none_match.contains_weak(etag):
                response = app.response_class(status=304)
                response.set_etag(etag)
            else:
                raw = uploads.photo_bytes(directory, index)
                if raw is None or sha256(raw).hexdigest() != digest:
                    abort(409, 'Контрольна сума оригіналу не збігається.')
                cache_thumbnail(directory, index, digest, raw)
                with Image.open(BytesIO(raw)) as image:
                    mimetype = image.get_format_mimetype()
                response = send_file(BytesIO(raw), mimetype=mimetype or 'application/octet-stream', etag=etag)
            response.headers['Cache-Control'] = 'private, no-cache'
            return response
        with ZipFile(directory / 'originals.zip') as archive:
            names = json.loads(archive.read('lot.json'))['photos']
            if not 1 <= index <= len(names):
                abort(404)
            name = names[index - 1]
            raw = archive.read(name)
        return send_file(BytesIO(raw), mimetype={'jpg': 'image/jpeg', 'png': 'image/png',
                                                'webp': 'image/webp'}[name.rsplit('.', 1)[-1]])

    manual_labels = {
        'type': 'Тип предмета', 'brand': 'Бренд', 'model': 'Модель', 'material': 'Матеріал',
        'condition': 'Стан', 'package_weight_kg': 'Вага посилки, кг',
        'package_length_cm': 'Довжина посилки, см', 'package_width_cm': 'Ширина посилки, см',
        'package_height_cm': 'Висота посилки, см', 'price_usd': 'Ціна, USD',
        'buyer_shipping_usd': 'Оплата доставки покупцем, USD', 'fx_uah_per_usd': 'Курс, грн за USD',
        'cost_uah': 'Собівартість, грн', 'fee_pct': 'Комісія, %', 'fixed_fee': 'Фіксована комісія, USD',
        'packing_uah': 'Пакування, грн', 'ad_uah': 'Реклама, грн', 'tax_uah': 'Податки, грн',
        'conversion_uah': 'Конвертація, грн', 'returns_uah': 'Повернення, грн', 'other_uah': 'Інше, грн',
    }

    @app.get('/diagnostics/prime-tariff')
    def prime_tariff():
        from p113_card import prime_diagnostics

        if os.environ.get('LOTNEXO_FREE_RESEARCH') != '1':
            return jsonify({'status': 'SOURCE_UNAVAILABLE', 'reason': 'FREE_RESEARCH_DISABLED'})
        response = jsonify(prime_diagnostics())
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/diagnostics/p115-acceptance')
    def p115_acceptance():
        if analysis_queue is None or os.environ.get('LOTNEXO_P115_ACCEPTANCE') != '1':
            abort(404)
        revision = os.environ.get('RENDER_GIT_COMMIT', '')
        return jsonify(profile='P115_FREE_ACCEPTANCE',
                       revision=revision if re.fullmatch('[0-9a-f]{40}', revision) else None,
                       paid=False, authorization_enabled=analysis_queue.enabled('owner'),
                       instance=acceptance_boot)

    @app.get('/diagnostics/p115-storage')
    def p115_storage_traffic():
        if owner_sessions is None or not hasattr(storage, 'traffic_receipt'):
            abort(404)
        configured = os.environ.get('LOTNEXO_STORAGE_REMAINING_BYTES', '')
        return jsonify(storage.traffic_receipt(int(configured) if configured.isascii() and configured.isdecimal() else None))

    @app.post('/case/<case_id>/hybrid-preflight')
    def hybrid_preflight(case_id):
        if owner_sessions is None or analysis_queue is None or photo_analysis is None:
            abort(404)
        from tempfile import TemporaryDirectory
        from time import monotonic
        from p115_hybrid import ROLE_LABELS, prepare_hold
        from p115_worker import card_lock
        from p1188_photo_quality import VisionQualityReview
        from s1_acceptance import StopRun

        directory = get_case(case_id, hydrate=False)
        case = read_case(directory)
        if request.form.get('hold_sha256') != case['archive_sha256']:
            abort(409, 'Оновіть картку, щоб підтвердити поточний HOLD.')
        overrides = {str(index): request.form[f'role_{index}']
                     for index in range(1, len(case['photo_sha256']) + 1)
                     if request.form.get(f'role_{index}')}
        if request.form.get('reviewed_roles') == 'lot001':
            if (case['lot'], len(case['photo_sha256']), case['main_photo']) != ('LOT-001', 18, 18):
                abort(409, 'Набір фотографій не відповідає уточненню.')
            overrides.update({'1': 'scale', '18': 'product'})
        lock = card_lock(case_id)
        if not lock.acquire(blocking=False):
            abort(409, 'Картка вже обробляється. Дочекайтеся завершення та перевірте квитанцію.')
        try:
            with TemporaryDirectory() as work:
                started = monotonic()
                try:
                    if uploads and uploads.lazy:
                        uploads.ensure_archive(case_id)
                    prepared = prepare_hold(directory, photo_analysis(directory), Path(work), role_overrides=overrides)
                except VisionQualityReview:
                    abort(409, 'Для аналізу потрібні щонайменше два чіткі різні ракурси товару. '
                               'Додайте загальний кадр і фото з іншого боку або чітку деталь.')
                except (ValueError, OSError, StopRun, TypeError, BadZipFile):
                    app.logger.warning("P109 preflight failed while verifying the HOLD or preparing the package")
                    abort(409, 'Не вдалося перевірити пакет або прив’язку до HOLD.')
                receipt = prepared.receipt
                receipt['prepare_ms'] = round((monotonic() - started) * 1000)
                if hybrid_counter is not None:
                    try:
                        receipt = hybrid_counter.receipt(prepared)
                    except StopRun as error:
                        reason = str(error)
                        receipt |= {'status': ('RATE_UNVERIFIED' if reason == 'P109_CURRENT_PRICE_NOT_VERIFIED'
                                                else 'COUNT_UNAVAILABLE')}
                    except (ValueError, OSError):
                        receipt |= {'status': 'COUNT_UNAVAILABLE'}
            if github_bridge is not None:
                try:
                    job = github_bridge.stage(case_id, prepared)
                except (RuntimeError, OSError, ValueError):
                    receipt |= {'status': 'COUNT_UNAVAILABLE'}
                else:
                    return redirect(url_for('github_count_receipt', case_id=case_id, job=job), code=303)
        finally:
            lock.release()
        if request.accept_mimetypes.best == 'application/json':
            return jsonify(receipt)
        return render_template_string(HYBRID_RECEIPT, receipt=receipt, case_id=case_id, roles=ROLE_LABELS)

    @app.get('/case/<case_id>/hybrid-result')
    def github_latest_count(case_id):
        if github_bridge is None:
            abort(404)
        case = read_case(get_case(case_id))
        job = github_bridge.store.command('latest', case=case_id, hold=case['archive_sha256'])
        if not job:
            abort(404, 'Для збереженого HOLD ще немає квитанції підрахунку.')
        return redirect(url_for('github_count_receipt', case_id=case_id, job=job), code=303)

    @app.get('/case/<case_id>/hybrid-result/<job>')
    def github_count_receipt(case_id, job):
        if github_bridge is None or not re.fullmatch(r'[a-f0-9]{32}', job):
            abort(404)
        from p115_hybrid import ROLE_LABELS

        case = read_case(get_case(case_id))
        receipt = github_bridge.receipt(job, case_id)
        if not receipt or receipt.get('kind') == 'EBAY_READ' or receipt['hold_sha256'] != case['archive_sha256'] or receipt['lot'] != case['lot']:
            abort(404)
        paid_quote = None
        if github_bridge.paid is not None and receipt['status'] == 'OWNER_APPROVAL_REQUIRED':
            try:
                approval = github_bridge.paid.approval()
                if (approval['case_id'], approval['hold_sha256'], approval['count_id']) == (
                        case_id, case['archive_sha256'], job):
                    paid_quote = job
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return render_template_string(HYBRID_RECEIPT, receipt=receipt, case_id=case_id,
                                      roles=ROLE_LABELS, paid_quote=paid_quote,
                                      recovery_job=job if receipt.get('can_recover') else None)

    @app.post('/case/<case_id>/hybrid-recover/<job>')
    def github_recover_count(case_id, job):
        if github_bridge is None or not re.fullmatch('[a-f0-9]{32}', job):
            abort(404)
        from p115_hybrid import rebuild_counted
        from p115_worker import card_lock
        from tempfile import TemporaryDirectory

        directory = get_case(case_id)
        with card_lock(case_id), TemporaryDirectory() as work:
            case = read_case(directory)
            row = github_bridge.store.command('read', id=job)
            if not row or row['case'] != case_id:
                abort(404)
            quote = row['receipt']
            if (row['state'] not in ('FAILED', 'RETRYABLE') or row['run'] is not None or row['tokens'] is not None
                    or quote.get('kind') == 'EBAY_READ' or quote.get('lot') != case['lot']
                    or quote.get('hold_sha256') != case['archive_sha256']):
                abort(409, 'Підрахунок ще триває або попередню квитанцію неможливо відновити.')
            try:
                prepared = rebuild_counted(directory, quote, Path(work))
                replacement = github_bridge.stage(case_id, prepared)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                abort(409, 'Не вдалося відновити перевірений пакет підрахунку.')
        return redirect(url_for('github_count_receipt', case_id=case_id, job=replacement), code=303)

    @app.post('/case/<case_id>/hybrid-paid/<quote>')
    def github_stage_paid(case_id, quote):
        if github_bridge is None or github_bridge.paid is None or not re.fullmatch('[a-f0-9]{32}', quote):
            abort(404)
        from p115_worker import card_lock

        directory = get_case(case_id)
        with card_lock(case_id):
            scope = {'case': case_id, 'hold': read_case(directory)['archive_sha256']}
            existing = github_bridge.paid.store.command('lookup', **scope)
            if existing:
                return redirect(url_for('display', case_id=case_id), code=303)
            try:
                job = github_bridge.paid.stage(case_id, directory, quote)
            except (RuntimeError, OSError, ValueError, KeyError, TypeError, ArithmeticError):
                if github_bridge.paid.store.command('lookup', **scope):
                    return redirect(url_for('display', case_id=case_id), code=303)
                abort(409, 'Платний допуск або відповідність квитанції не підтверджено.')
        if request.accept_mimetypes.best == 'application/json':
            return jsonify(job=job, status='STAGED'), 202
        return redirect(url_for('display', case_id=case_id), code=303)

    @app.get('/assets/p115-count-receipt.js')
    def github_receipt_script():
        return send_file(Path(__file__).with_name('p115_count_receipt.js'), mimetype='application/javascript')

    @app.post('/bridge/p115-count/<job>/<operation>')
    def github_count_worker(job, operation):
        if github_bridge is None or not re.fullmatch(r'[a-f0-9]{32}', job) or operation not in ('claim', 'progress', 'finish', 'reject', 'paid-finish', 'paid-checkpoint', 'ebay-finish'):
            abort(404)
        from cryptography.exceptions import InvalidSignature
        from p115_github_bridge import github_identity

        auth = request.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            abort(401)
        try:
            run = github_identity(auth.removeprefix('Bearer '), github_bridge.revision)
        except (ValueError, KeyError, TypeError, OSError, InvalidSignature):
            abort(403)
        try:
            if operation == 'claim':
                payload, digest, mode = github_bridge.claim_transfer(job, run)
                return payload, 200, {'Content-Type': 'application/json', 'Content-Encoding': 'gzip',
                                      'X-LOTNEXO-Payload-SHA256': digest,
                                      'X-LOTNEXO-Mode': mode}
            if operation == 'ebay-finish':
                data = request.get_json(silent=True)
                if (not isinstance(data, dict) or not isinstance(data.get('metadata'), dict)
                        or not isinstance(data.get('payload_sha256'), str)):
                    abort(400)
                if github_bridge.store.command('ebay_finish', id=job, run=run, revision=github_bridge.revision,
                        payload_sha256=data['payload_sha256'], metadata=data['metadata']) is not True:
                    abort(409)
                github_bridge.discard(job)
                return jsonify(ok=True)
            if operation == 'paid-checkpoint':
                if github_bridge.paid is None:
                    abort(404)
                data = request.get_json(silent=True)
                rid = data.get('request_id') if isinstance(data, dict) else None
                if not isinstance(rid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', rid):
                    abort(400)
                if github_bridge.paid.store.command('checkpoint', id=job, run=run,
                        revision=github_bridge.revision, request_id=rid) is not True:
                    abort(409)
                return jsonify(ok=True)
            if operation == 'paid-finish':
                if github_bridge.paid is None:
                    abort(404)
                response = request.get_json(silent=True)
                if not isinstance(response, dict):
                    abort(400)
                github_bridge.paid.receive(job, run, response)
                return jsonify(ok=True)
            if operation == 'progress':
                data = request.get_json(silent=True)
                elapsed = data.get('elapsed_ms') if isinstance(data, dict) else None
                if type(elapsed) is not int or not 0 <= elapsed <= 600000:
                    abort(400)
                if github_bridge.store.command('progress', id=job, run=run,
                                               revision=github_bridge.revision, elapsed_ms=elapsed) is not True:
                    abort(409)
                return jsonify(ok=True)
            if operation == 'finish':
                data = request.get_json(silent=True)
                if not isinstance(data, dict):
                    abort(400)
                tokens = data.get('tokens')
                elapsed = data.get('elapsed_ms')
                if type(elapsed) is not int or not 0 <= elapsed <= 600000:
                    abort(400)
                digest = data.get('payload_sha256')
                if type(tokens) is not int or not 1 <= tokens <= 10000000 or not isinstance(digest, str):
                    abort(400)
                if github_bridge.store.command('finish', id=job, run=run, revision=github_bridge.revision,
                                               tokens=tokens, payload_sha256=digest, elapsed_ms=elapsed) is not True:
                    abort(409)
            else:
                if github_bridge.store.command('reject', id=job, run=run, revision=github_bridge.revision) is not True:
                    abort(409)
            github_bridge.discard(job)
        except (ValueError, OSError, RuntimeError):
            abort(409)
        return jsonify(ok=True)

    @app.get('/diagnostics/p115-recognition')
    def p115_recognition():
        if analysis_queue is None:
            abort(404)
        from p115_research import component_status

        return jsonify(component_status(probe=request.args.get('sources') == '1'))

    @app.post('/case/<case_id>/analysis-authorization')
    def analysis_authorization(case_id):
        get_case(case_id)
        if analysis_queue is None or os.environ.get('LOTNEXO_PERMANENT_PAID') != '1':
            abort(404)
        if request.form.get('action') == 'revoke':
            analysis_queue.revoke('owner')
        elif request.form.get('action') == 'authorize':
            from market_profit import amount

            amounts = {}
            for key in ('lot', 'day', 'month'):
                value = amount(request.form.get(key))
                if value is None or value * 1_000_000 != int(value * 1_000_000):
                    return 'Вкажіть коректні межі бюджету в доларах США.', 400
                amounts[key] = int(value * 1_000_000)
            try:
                analysis_queue.authorize('owner', **amounts)
            except ValueError:
                return 'Перевірте межі бюджету на лот, день і місяць.', 400
        else:
            abort(400)
        return redirect(url_for('display', case_id=case_id), code=303)

    @app.post('/case/<case_id>/analyse-card')
    def analyse_card(case_id):
        if analysis_queue is not None and request.form.get('manual') == '1':
            from p115_worker import card_lock

            get_case(case_id)
            with card_lock(case_id):
                return apply_card_analysis(case_id)
        return apply_card_analysis(case_id)

    def apply_card_analysis(case_id):
        from market_profit import amount
        from p110_photo_evidence import scan
        from p111_research import photo_audit_leads, regional_queries
        from p113_card import estimate_commercial, structure, taxonomy
        from p114_recognition import catalogue_photo_leads, field_estimates, repeated_markings

        directory = get_case(case_id, hydrate=analysis_queue is None)
        case = read_case(directory)
        path = directory / 'commercial.json'
        card = load(path) if path.is_file() else {
            'status': 'REVIEW', 'fields': {}, 'seo': {}, 'manufacturer_reference': {}, 'commercial': {},
            'cost_usd': '0', 'publication_enabled': False, 'hold_archive_sha256': case['archive_sha256'],
        }
        if analysis_queue is not None and request.form.get('manual') != '1':
            from p115_worker import RECOGNITION_REVISION

            state = analysis_queue.enqueue('owner', case_id, case['archive_sha256'],
                                           refresh_revision=RECOGNITION_REVISION)['status']
            if state == 'QUEUED':
                app.extensions['p115_queue_wakeup'].set()
            if request.accept_mimetypes.best == 'application/json':
                return jsonify(status=state, label=queue_labels.get(state)), 202
            return redirect(url_for('display', case_id=case_id), code=303)
        if request.form.get('manual') == '1':
            values = {}
            card['owner_fields'] = {}
            for key in manual_labels:
                value = request.form.get(key, '').strip()
                if not value:
                    continue
                if key in FIELD_LABELS:
                    if len(value) > 120:
                        return 'Скоротіть значення характеристики до 120 символів.', 400
                    card['owner_fields'][key] = value
                elif amount(value) is None or (key == 'fee_pct' and amount(value) > 100):
                    return 'Перевірте числові значення та ставку комісії.', 400
                else:
                    values[key.removeprefix('package_')] = str(amount(value))
            card['owner_inputs'] = values
        else:
            try:
                photos = scan(directory / 'originals.zip')
                if photos['seal']['archive_sha256'] != case['archive_sha256']:
                    raise ValueError
                summary = photo_audit_leads(photos, case['photo_sha256'])
            except (OSError, ValueError, BadZipFile):
                return 'Цілісність фото не підтверджено.', 409
            research = card.setdefault('research', {})
            research['photo_audit'] = summary
            research['catalogue_photo_leads'] = catalogue_photo_leads(photos)
            research['marking_review'] = repeated_markings(photos)
            if not card.get('fields', {}).get('type') and not summary['queries'] and not research['catalogue_photo_leads']:
                research['economy_fallback'] = {'status': 'COUNT_AND_OWNER_APPROVAL_REQUIRED',
                                                'target_usd': '0.04', 'paid_requests': 0}
            else:
                research.pop('economy_fallback', None)
            identity = (card.get('fields') or {}).get('type') or (card.get('owner_fields') or {}).get('type')
            research['regional_queries'] = regional_queries(identity)
            if (identity or summary['queries'] or research['catalogue_photo_leads']) and os.environ.get('LOTNEXO_FREE_RESEARCH') == '1':
                from p112_visual_search import discover_olx_listings, listing_thumbnails, visual_candidates

                queries = [*summary['queries'], *research['catalogue_photo_leads']]
                phrase = queries[0].get('value') if queries else None
                if not phrase and queries:
                    ref = queries[0]['reference']
                    phrase = f"{ref['brand']} {ref['model']}"
                leads = discover_olx_listings(phrase or identity)
                research['visual_listing_leads'] = leads
                research['visual_candidates'] = visual_candidates(photos, listing_thumbnails(leads))
            category = (card.get('commercial') or {}).get('category') or {}
            if category.get('status') != 'TAXONOMY_MATCH':
                suggestion = taxonomy(identity)
                if suggestion:
                    card.setdefault('commercial', {})['category'] = suggestion
            card['p113_status'] = ('Безкоштовну перевірку завершено.' if identity else
                                   'Фото перевірено. Для ідентифікації потрібні підтверджені дані.')
        estimate_commercial(field_estimates(structure(card)))
        if request.form.get('manual') != '1' and os.environ.get('LOTNEXO_FREE_RESEARCH') == '1':
            shipping = card['commercial'].get('shipping') or {}
            if shipping.get('tariff_source'):
                from p113_card import prime_diagnostics

                check = prime_diagnostics()
                shipping['source_verification'] = check['status']
                shipping['source_diagnostics'] = check
                if shipping['source_verification'] == 'RATE_REVIEW':
                    estimate_commercial(card)
        save_state(directory, 'commercial.json', card)
        return redirect(url_for('display', case_id=case_id), code=303)

    @app.get('/assets/p115-analysis.js')
    def analysis_script():
        if analysis_queue is None:
            abort(404)
        return send_file(Path(__file__).with_name('p115_analysis.js'), mimetype='text/javascript')

    @app.get('/case/<case_id>/analysis-status')
    def analysis_status(case_id):
        if analysis_queue is None:
            abort(404)
        directory = get_case(case_id, hydrate=False)
        case = read_case(directory)
        current = analysis_queue.lookup('owner', case_id, case['archive_sha256'])
        if current and current['status'] == 'RESULT_READY':
            from p115_worker import import_results

            import_results(analysis_queue, root, save_state, 'owner', case_id,
                           hydrate=uploads.ensure_archive if uploads and uploads.lazy else None)
            current = analysis_queue.lookup('owner', case_id, case['archive_sha256'])
        status = current['status'] if current else ''
        return jsonify(status=status, label=queue_labels.get(status, 'Готово до аналізу'))

    @app.get('/case/<case_id>')
    def display(case_id):
        directory = get_case(case_id, hydrate=False)
        bridge_paid_status = None
        if github_bridge is not None and github_bridge.paid is not None:
            case = read_case(directory)
            job = github_bridge.paid.store.command('lookup', case=case_id, hold=case['archive_sha256'])
            if job:
                try:
                    row = github_bridge.paid.import_ready(job, lambda item: get_case(item, hydrate=False), save_state,
                                                         hydrate=uploads.ensure_archive if uploads and uploads.lazy else None)
                except (RuntimeError, OSError, ValueError, KeyError, TypeError):
                    row = github_bridge.paid.store.command('read', id=job)
                bridge_paid_status = row.get('state') if row else None
        if analysis_queue is not None:
            from p115_worker import import_results

            import_results(analysis_queue, root, save_state, 'owner', case_id,
                           hydrate=uploads.ensure_archive if uploads and uploads.lazy else None)
        card = directory / 'commercial.json'
        case = read_case(directory)
        analysis = photo_analysis(directory) if photo_analysis and (directory / 'originals.zip').is_file() else None
        from p112_commercial import status_label

        if analysis:
            from p108_analysis import ebay_photo_order
            ebay_order = ebay_photo_order(analysis, case)
        else:
            ebay_order = []
        result = load(card) if card.is_file() else None
        if result:
            from p113_card import estimate_commercial, structure

            from p114_recognition import field_estimates

            estimate_commercial(field_estimates(structure(result)))
        from p115_hybrid import ROLE_LABELS
        from p115_ebay_draft import BLOCKERS, active_browse_evidence, draft_for

        ebay_readiness = None
        if (analysis_queue is not None and result
                and result.get('hold_archive_sha256', case['archive_sha256']) == case['archive_sha256']):
            ebay_readiness = draft_for(case, result, ebay_order, include_market_evidence=False)

        return render_template_string(PAGE, ebay_readiness=ebay_readiness, ebay_blocker_labels=BLOCKERS, case=case, hybrid_roles=ROLE_LABELS,
                                      github_count_enabled=github_bridge is not None, bridge_paid_status=bridge_paid_status,
                                      permanent_queue=analysis_queue is not None, queue_labels=queue_labels, permanent_paid=analysis_queue is not None and os.environ.get('LOTNEXO_PERMANENT_PAID') == '1', queue_status=analysis_queue.lookup('owner', case_id, case['archive_sha256']) if analysis_queue else None, status_label=status_label, ebay_order=ebay_order,
                                      result=result, manual_labels=manual_labels, browse_evidence=active_browse_evidence(result or {}),
                                      receipt=(directory / 'validation.json').is_file(), labels=FIELD_LABELS,
                                      local_validation=(directory / 'local-validation.json').is_file(),
                                      uploads=uploads is not None, analysis=analysis, photo_analysis_enabled=photo_analysis is not None,
                                      commercial=(('Категорія', 'category'), ('Ціна', 'valuation'), ('Доставка', 'shipping'),
                                                  ('Митниця', 'customs'), ('США та Україна', 'market_comparison'), ('Прибуток', 'profit'), ('Правила продажу', 'compliance')))

    if photo_analysis:
        from p108_analysis import register_analysis
        register_analysis(app, photo_analysis, get_case, read_case)

    def read_card(directory):
        card = directory / 'commercial.json'
        return {'case': read_case(directory), 'commercial': load(card) if card.is_file() else None}

    def lot_name(case):
        name = case['lot']
        if not re.fullmatch(r'LOT-[0-9]{3,8}', name):
            abort(409, 'Некоректний номер збереженого лота.')
        return name

    @app.post('/case/<case_id>/ebay-metadata')
    def verify_ebay_metadata(case_id):
        if analysis_queue is None:
            abort(404)
        from p113_card import taxonomy
        from p115_ebay_metadata import automatic_category, category_metadata, evidence_product_type, store_category_check
        from p115_worker import card_lock
        from requests import RequestException

        directory = get_case(case_id)
        identifier = request.form.get('category_id', '').strip()
        condition = request.form.get('condition_id') or None
        before = read_card(directory)
        if before['commercial'] is None:
            abort(409, 'Спочатку виконайте аналіз товару.')
        verified_type = evidence_product_type(before['commercial'])
        with_image = request.form.get('ebay_image') == '1'
        if with_image and (github_bridge is None or photo_analysis is None):
            abort(409, 'Пошук за фото недоступний.')
        if github_bridge is not None and (with_image or not os.environ.get('EBAY_CLIENT_ID') or not os.environ.get('EBAY_CLIENT_SECRET')
                                         or os.environ.get('LOTNEXO_EBAY_TAXONOMY') != '1'):
            from catalog_policy import p115_category_type
            from p115_ebay_metadata import analogue_context, category_facts, specifics_digest, visual_category_facts
            from p115_hybrid import Prepared, payload_digest
            from p115_research import verified_search_phrase

            if identifier and not re.fullmatch('[1-9][0-9]{0,11}', identifier):
                abort(400, 'Перевірте ID категорії.')
            if not identifier and not verified_type:
                abort(409, 'Спочатку підтвердьте тип предмета.')
            from datetime import datetime, timezone

            payload = {'checked_day': datetime.now(timezone.utc).date().isoformat(), 'kind': 'EBAY_READ', 'category_id': identifier, 'identity': verified_type or '',
                       'category_query': p115_category_type(verified_type or ''),
                       'category_facts': category_facts(before['commercial']),
                       'visual_facts': visual_category_facts(before['commercial']),
                       'analogue_context': analogue_context(before['commercial']),
                       'market_query': verified_search_phrase(before['commercial'], include_visual=False) or verified_type or '',
                       'refined_query': verified_search_phrase(before['commercial']) or verified_type or '',
                       'hold_sha256': before['case']['archive_sha256'],
                       'specifics_sha256': specifics_digest(before['commercial']), 'condition_id': condition}
            receipt = dict(payload)
            if with_image:
                from base64 import b64encode
                from p108_analysis import ebay_search_image

                try:
                    image = ebay_search_image(directory, before['case'], photo_analysis(directory))
                except (OSError, ValueError, KeyError, TypeError, BadZipFile):
                    abort(409, 'Головне фото не пройшло перевірку для пошуку.')
                payload['search_image'] = b64encode(image).decode('ascii')
                receipt['search_photo'] = before['case']['main_photo']
            receipt['payload_sha256'] = payload_digest(payload)
            try:
                job = github_bridge.stage(case_id, Prepared(payload, {}, receipt))
            except (RuntimeError, OSError, ValueError):
                abort(503, 'Захищена черга eBay тимчасово недоступна.')
            return redirect(url_for('github_ebay_result', case_id=case_id, job=job), code=303)
        try:
            from catalog_policy import p115_category_type

            if identifier:
                metadata = category_metadata(identifier)
            else:
                suggestion = taxonomy(p115_category_type(verified_type)) if verified_type else None
                metadata = automatic_category(before['commercial'], suggestion)
                if metadata is None:
                    return 'Однозначну категорію eBay не підтверджено. Перевірте докази або виберіть наявну підказку.', 409
        except (ValueError, KeyError, TypeError, RequestException):
            return 'Не вдалося підтвердити категорію та метадані eBay. Перевірте підключення й категорію.', 503
        with card_lock(case_id):
            data = read_card(directory)
            card = data['commercial']
            if (card is None or data['case']['archive_sha256'] != before['case']['archive_sha256']
                    or card.get('hold_archive_sha256', data['case']['archive_sha256']) != data['case']['archive_sha256']
                    or not identifier and evidence_product_type(card) != verified_type):
                abort(409)
            try:
                store_category_check(card, metadata, condition)
            except (ValueError, KeyError, TypeError):
                abort(409, 'Дані eBay не вдалося звірити з карткою.')
            save_state(directory, 'commercial.json', card)
        return redirect(url_for('display', case_id=case_id), code=303)

    @app.get('/case/<case_id>/ebay-result/<job>')
    def github_ebay_result(case_id, job):
        if github_bridge is None or not re.fullmatch('[a-f0-9]{32}', job):
            abort(404)
        from p115_ebay_metadata import analogue_context, automatic_category, category_facts, evidence_product_type, specifics_digest, store_category_check
        from p115_worker import card_lock
        from p115_research import verified_search_phrase

        directory = get_case(case_id)
        row = github_bridge.store.command('read', id=job)
        if not row or row['case'] != case_id or row['receipt'].get('kind') != 'EBAY_READ':
            abort(404)
        scope = row['receipt']
        result = row.get('ebay_result') or {}
        if row['state'] == 'EBAY_READY':
            with card_lock(case_id):
                data = read_card(directory)
                card = data['commercial']
                if (not card or data['case']['archive_sha256'] != scope['hold_sha256']
                        or specifics_digest(card) != scope['specifics_sha256']
                        or not scope['category_id'] and (evidence_product_type(card) != scope['identity']
                            or category_facts(card) != scope.get('category_facts', []))):
                    abort(409, 'Картку змінено. Запустіть нову звірку eBay.')
                browse = result.get('browse')
                if (verified_search_phrase(card, include_visual=False) or evidence_product_type(card) or '') != scope.get('market_query'):
                    browse = None
                if browse:
                    card.setdefault('commercial', {})['ebay_browse'] = browse | {'checked_at': result['checked_at'],
                                                                                'query': scope.get('market_query')}
                image_browse = result.get('image_browse') if (browse is not None
                    and scope.get('search_photo') == data['case']['main_photo']) else None
                analogues = result.get('analogues') if browse is not None and (not scope.get('search_photo') or image_browse) else None
                if analogues is not None and scope.get('analogue_context', analogue_context(card)) != analogue_context(card):
                    analogues = None
                if analogues is not None:
                    card.setdefault('commercial', {})['ebay_analogues'] = {
                        'offers': analogues, 'checked_at': result['checked_at'], 'query': scope.get('market_query')}
                if image_browse:
                    card.setdefault('commercial', {})['ebay_image_browse'] = image_browse | {
                        'checked_at': result['checked_at'], 'photo': scope['search_photo'],
                        'query': scope.get('market_query')}
                metadata = result.get('metadata')
                if metadata and (metadata['id'] == scope['category_id'] if scope['category_id'] else
                        automatic_category(card, result, metadata_for=lambda _: metadata) is not None):
                    store_category_check(card, metadata, scope['condition_id'])
                    card['commercial']['ebay_metadata']['verified_at'] = result['checked_at']
                    save_state(directory, 'commercial.json', card)
                    return render_template_string(EBAY_BRIDGE_PAGE, status='DONE', case_id=case_id,
                                                  message='Метадані eBay збережено.', browse=browse, image_browse=image_browse, analogues=analogues)
                if browse:
                    save_state(directory, 'commercial.json', card)
                category_status = result.get('category_status')
                message = ('Метадані eBay недоступні · ' + category_status
                           if category_status else 'Однозначної категорії не знайдено.')
                return render_template_string(EBAY_BRIDGE_PAGE, status='DONE', case_id=case_id,
                                              message=message, candidates=result.get('candidates'), browse=browse, image_browse=image_browse, analogues=analogues)
        pending = row['state'] in ('STAGED', 'CLAIMED')
        message = 'Очікуємо відповідь eBay.' if pending else 'Звірка eBay не завершилася. Перевірте доступ у GitHub.'
        return render_template_string(EBAY_BRIDGE_PAGE, status='COUNT_PENDING' if pending else 'DONE',
                                      case_id=case_id, message=message)

    @app.get('/case/<case_id>/ebay-draft.zip')
    def ebay_draft_archive(case_id):
        if analysis_queue is None or photo_analysis is None:
            abort(404)
        from tempfile import TemporaryFile
        from p108_analysis import ebay_photo_order
        from p113_card import estimate_commercial, structure
        from p114_recognition import field_estimates
        from p115_ebay_draft import draft_for, write_draft

        directory = get_case(case_id)
        data = read_card(directory)
        case, card = data['case'], data['commercial']
        if card is None:
            abort(409, 'Спочатку виконайте аналіз товару.')
        estimate_commercial(field_estimates(structure(card)))
        output = TemporaryFile()
        try:
            draft = draft_for(case, card, ebay_photo_order(photo_analysis(directory), case))
            write_draft(directory, case, draft, output)
        except (OSError, ValueError, KeyError, TypeError, BadZipFile):
            output.close()
            abort(409, 'Не вдалося перевірити картку та фотографії HOLD.')
        return send_file(output, mimetype='application/zip', as_attachment=True,
                         download_name=lot_name(case) + '-ebay-draft.zip')

    @app.get('/case/<case_id>/card.json')
    def card_json(case_id):
        card = read_card(get_case(case_id, hydrate=False))
        response = jsonify(card)
        response.headers.set('Content-Disposition', 'attachment', filename=lot_name(card['case']) + '.json')
        return response

    @app.get('/case/<case_id>/originals.zip')
    def download(case_id):
        directory = get_case(case_id)
        filename = lot_name(load(directory / 'case.json')) + '.zip'
        return send_file(directory / 'originals.zip', as_attachment=True, download_name=filename)

    @app.get('/backup.zip')
    def backup_all():
        directories = [path.parent for path in sorted(root.glob('*/case.json'))
                       if re.fullmatch(r'[0-9a-f]{32}', path.parent.name)]
        if uploads and uploads.lazy:
            directories = sorted(set(directories) | {root / case for case in uploads.legacy})
        if not directories:
            abort(404, 'Збережених лотів ще немає.')
        cards = [(get_case(directory.name, hydrate=False), read_card(directory)) for directory in directories]
        counts = Counter(lot_name(card['case']) for _, card in cards)
        created = datetime.now(ZoneInfo('Europe/Kyiv'))
        manifest = {'version': 1, 'created_at': created.isoformat(), 'lots': []}
        output = TemporaryFile()
        try:
            with ZipFile(output, 'w', compression=ZIP_STORED) as backup:
                for directory, card in cards:
                    # Rehydrate and verify one HOLD at a time, stopping on the first failure.
                    get_case(directory.name)
                    case = card['case']
                    lot = lot_name(case)
                    prefix = f'{lot}-{directory.name}/' if counts[lot] > 1 else ''
                    photo_path, card_path = f'{prefix}{lot}.zip', f'{prefix}{lot}.json'
                    digest = sha256()
                    with (directory / 'originals.zip').open('rb') as source, backup.open(photo_path, 'w') as target:
                        for block in iter(lambda: source.read(1024 * 1024), b''):
                            digest.update(block)
                            target.write(block)
                    if digest.hexdigest() != case['archive_sha256']:
                        abort(409, 'Контрольна сума фотоархіву не збігається.')
                    card_bytes = json.dumps(card, ensure_ascii=False, indent=2).encode('utf-8')
                    backup.writestr(card_path, card_bytes)
                    manifest['lots'].append({
                        'lot': lot, 'case_id': directory.name, 'originals': photo_path, 'card': card_path,
                        'archive_sha256': digest.hexdigest(), 'card_sha256': sha256(card_bytes).hexdigest(),
                        'photo_sha256': case['photo_sha256'], 'photo_order': case['photo_order'],
                        'main_photo': case['main_photo'],
                    })
                backup.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
            size = output.tell()
            output.seek(0)
            response = send_file(output, mimetype='application/zip', as_attachment=True,
                                 download_name=created.strftime('LOTNEXO-backup-%Y%m%d-%H%M%S-%f%z.zip'))
            response.content_length = size
            return response
        except BaseException:
            output.close()
            raise

    return app


def ingest(directory, bundle, *, storage=None, analysis_seal=None, online=False, research_inputs=None, economy=False):
    def persist(member, data):
        if storage:
            storage.put(directory.name, member, json.dumps(data, ensure_ascii=False).encode())
        durable_report(directory / member, data)

    case = load(directory / 'case.json')
    seal = analysis_seal or {key: case[key] for key in ('lot', 'archive_sha256', 'photo_sha256')}
    if seal['lot'] != case['lot']:
        raise ValueError('Пакет належить іншому лоту.')
    with ZipFile(bundle) as package:
        names = package.namelist()
        if len(set(names)) != len(names):
            raise ValueError('Неоднозначний пакет результату.')

        def read(name):
            if package.getinfo(name).file_size > 4 * 1024 * 1024:
                raise ValueError('Завеликий запис результату.')
            return json.loads(package.read(name))

        photo_map = {}
        if economy:
            lineage = read('lot-004-20261201/lineage.json')
            seal, source = lineage['candidate'], lineage['source']
            original_hashes = case['photo_sha256']
            if (seal['lot'] != case['lot'] or source['lot'] != case['lot']
                    or len(set(original_hashes)) != len(original_hashes)
                    or sorted(source['photo_sha256']) != sorted(original_hashes)
                    or len(lineage['frames']) != len(seal['photo_sha256'])):
                raise ValueError('P109: джерело не відповідає HOLD.')
            for index, frame in enumerate(lineage['frames'], 1):
                source_index = frame['source_index']
                if (type(source_index) is not int or not 1 <= source_index <= len(source['photo_sha256'])
                        or frame['analysis_index'] != index
                        or frame['original_sha256'] != source['photo_sha256'][source_index - 1]
                        or frame['analysis_sha256'] != seal['photo_sha256'][index - 1]):
                    raise ValueError('P109: зіставлення фото пошкоджено.')
                photo_map[index] = original_hashes.index(frame['original_sha256']) + 1
            if len(set(photo_map.values())) != len(photo_map):
                raise ValueError('P109: повторене джерельне фото.')
        intake = read('intake.json') if 'intake.json' in names else None
        if intake is not None and intake.get('seal') != seal:
            raise ValueError('Квитанція належить іншому архіву.')
        if intake is not None and intake.get('status') == 'VALIDATED_WITHOUT_GENERATION':
            if economy:
                raise ValueError('P109: потрібен комерційний результат.')
            if intake.get('paid_requests') != 0 or intake.get('budget_reserved') is not False:
                raise ValueError('Некоректний нульовий результат.')
            persist('validation.json', intake)
            return
        prefix = 'lot-004-20261201/evidence/'
        reservation = read('lot-004-20261201/reservation.json')
        if any(reservation.get(field) != value for field, value in seal.items()):
            raise ValueError('Резервування належить іншому архіву.')
        raw = read(prefix + case['lot'] + '-card.json')
        ledger = read(prefix + 'run.json')
        review = read(prefix + 'commercial-review.json')
        if economy != (ledger.get('profile') == 'P109_ECONOMY'):
            raise ValueError('Невідповідний режим імпорту профілю аналізу.')
        if (raw.get('lot') != case['lot'] or review.get('lot') != case['lot']
                or ledger.get('blind_sha256') != seal['archive_sha256']):
            raise ValueError('Поля результату не відповідають лоту.')
    supplied = dict(research_inputs or {})
    if economy and supplied and supplied.pop('seal', None) != seal:
        raise ValueError('P111: джерела не прив’язано до пакета аналізу.')
    supplied['bound_photo_sha256'] = case['photo_sha256']
    if online and not supplied.get('photo_audit'):
        from p110_photo_evidence import scan

        supplied['photo_audit'] = scan(directory / 'originals.zip')
    report = audit(raw, review, ledger, supplied, ResearchCache(directory / 'research.db'),
                   today=date.today(), online=online)
    from p108_assessment import field_assessment, manufacturer, measurement_references, profit, visible_defects

    evidence = (raw.get('review_card') or {}).get('evidence') or {}

    if photo_map:
        for entries in evidence.values():
            for entry in entries:
                entry['photos'] = [photo_map[index] for index in entry.get('photos', []) if index in photo_map]
        for lead in report['visual_search_plan']:
            lead['photos'] = [photo_map[index] for index in lead['photos'] if index in photo_map]

    fields = {key: row['confirmed'] for key, row in report['attributes'].items()}
    fields['manufacturer'] = manufacturer(evidence)
    fields['defect'] = visible_defects(evidence)
    for field in ('condition', 'completeness', 'length_cm', 'width_cm', 'height_cm', 'weight_kg'):
        statuses = {'SELLER_VERIFIED', 'PHOTO_MEASUREMENT'} if field.endswith(('_cm', '_kg')) else {
            'SELLER_VERIFIED', 'PHOTO_OBSERVATION'}
        fields[field] = evidence_value(evidence, field, statuses)
    commercial = {key: report[key] for key in
                  ('category', 'valuation', 'shipping', 'customs', 'compliance', 'market_comparison')}
    metered = sum((Decimal(row['metered_usd']) for row in ledger['attempts']), Decimal(0))
    profit_inputs = {'ai_cost_usd': str(metered)}
    market_comparison = commercial['market_comparison']
    for region, currency in (('US', 'usd'), ('UA', 'uah')):
        market = market_comparison.get(region) or {}
        if market.get('status') == 'MEDIAN_COMPLETED_SALES':
            profit_inputs[f'{region.lower()}_price_{currency}'] = market.get('price')
    if market_comparison.get('rate'):
        profit_inputs['fx_uah_per_usd'] = market_comparison['rate']['value']
    commercial['profit'] = profit(profit_inputs | (supplied.get('profit_inputs') or {}))
    if analysis_seal:
        category = review.get('category') or {}
        if review.get('checks', {}).get('category') is True and str(category.get('verified_id', '')).isdigit():
            commercial['category'] = (commercial.get('category') or {}) | {'status': 'TAXONOMY_MATCH', 'category_id': category['verified_id']}
        pricing = review.get('pricing') or {}
        if pricing.get('status') == 'MEDIAN_COMPLETED_SALES' and pricing.get('price') is not None:
            commercial['valuation'] = {key: pricing[key] for key in ('status', 'price', 'currency') if key in pricing}
    from p113_card import estimate_commercial, photo_inventory, structure

    previous_path = directory / 'commercial.json'
    previous = load(previous_path) if previous_path.is_file() else {}
    result = {
        'status': ((report.get('compliance') or {}).get('status')
                   if (report.get('compliance') or {}).get('status') in {'BLOCK', 'CLEAR'} else 'REVIEW'),
        'fields': fields, 'field_assessment': field_assessment(fields, evidence),
        **({'recognition_evidence': evidence} if economy else {}),
        'seo': report['seo'], 'commercial': commercial,
        'measurement_references': measurement_references(
            report['manufacturer_reference'], fields, evidence, raw),

        'research': {key: report[key] for key in ('source_plan', 'archive_search', 'catalogue_fallback', 'regional_queries', 'visual_search_plan',
                                                  'alternative_catalogue', 'verified_analogues', 'photo_audit', 'visual_candidates', 'visual_listing_leads')},
        'independent_quality': independent_score(fields, supplied.get('reference')),
        'field_coverage': {'answered': sum(value not in (None, '', []) for value in fields.values()),
                           'total': len(fields)},
        'leads': [url for url in dict.fromkeys(report['archived_source_leads'] + report['archive_search']['urls'] +
                                        report['catalogue_fallback']['urls'] + report['alternative_catalogue']['urls']) if urlsplit(url).scheme == 'https'
                  and urlsplit(url).hostname],
        'cost_usd': str(metered), 'manufacturer_reference': report['manufacturer_reference'],
        **({'analysis_profile': 'P109_ECONOMY', 'hold_photo_mapping': photo_map} if economy else {}),
        'analysis_archive_sha256': seal['archive_sha256'], 'hold_archive_sha256': case['archive_sha256'],
        'unresolved': review.get('unresolved'), 'publication_enabled': False,
    }
    for key in ('owner_fields', 'owner_inputs'):
        if key in previous:
            result[key] = previous[key]
    if ('p112_visual_comparison' in (previous.get('research') or {})
            and previous.get('hold_archive_sha256') == case['archive_sha256']):
        result['research']['p112_visual_comparison'] = previous['research']['p112_visual_comparison']
    inventory = photo_inventory(report.get('sale_scope'), len(seal['photo_sha256']), photo_map)
    if inventory:
        products = [part for part in inventory if part['role'] == 'PRODUCT']
        result['fields']['item_count'] = sum(part['quantity'] for part in products)
        result['fields']['inventory'] = inventory
        result['field_assessment']['item_count'] = {'status': 'DIRECT_EVIDENCE',
                                                    'photos': sorted({i for row in products for i in row['photos']})}
        result['field_coverage'] = {'answered': sum(value not in (None, '', []) for value in result['fields'].values()),
                                    'total': len(result['fields'])}
    estimate_commercial(structure(result))
    persist('commercial.json', result)


def follow(case, command, *, timeout=300, interval=5):
    """Resume collection from a recorded dispatch without sending a new run."""
    if not (case / 'transport' / 'dispatch.json').is_file():
        raise ValueError('DISPATCH_NOT_RECORDED')
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        status = json.loads(subprocess.check_output([*command, 'status', str(case / 'transport')], timeout=45))
        if status['state'] == 'COLLECTED':
            break
        if status['state'] == 'EXPIRED':
            raise ValueError('TRANSPORT_EXPIRED')
        run_id = status.get('run_id')
        if run_id:
            if not re.fullmatch(r'[0-9]{1,20}', run_id):
                raise ValueError('INVALID_RUN_ID')
            run = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/runs/{run_id}'], timeout=20))
            if (run.get('head_sha') != REVISION or run.get('run_attempt') != 1
                    or run.get('path') != '.github/workflows/lotnexo-signed-analysis.yml'):
                raise ValueError('UNEXPECTED_WORKER_RUN')
            if run.get('status') == 'completed':
                if run.get('conclusion') != 'success':
                    raise ValueError('TRANSPORT_RUN_FAILED')
                subprocess.run([*command, 'collect', str(case / 'transport')], check=True, timeout=90)
                break
        sleep(interval)
    else:
        raise TimeoutError('COLLECTION_PENDING')
    ingest(case, case / 'transport/result/analysis-evidence.zip')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('mode', choices=('serve', 'submit', 'collect', 'status', 'follow'))
    parser.add_argument('--case')
    parser.add_argument('--grant', type=Path)
    parser.add_argument('--signature', type=Path)
    parser.add_argument('--preview-origin', help='Exact URL of the owner-only Cloud HTTP portal')
    parser.add_argument('--port', type=int, default=5055)
    parser.add_argument('--wait', action='store_true', help='Wait and collect after successful submission')
    args = parser.parse_args()
    root = args.root.resolve()
    if args.mode == 'serve':
        app = create_app(root, os.environ.get('LOTNEXO_TEST_PASSWORD', ''),
                         preview_origin=args.preview_origin)
        if args.preview_origin:
            from waitress import serve

            if urlsplit(args.preview_origin).hostname.split('--')[-2] != str(args.port):
                parser.error('preview origin must match the configured portal port')
            serve(app, host='0.0.0.0', port=args.port, threads=4,
                  max_request_body_size=app.config['MAX_CONTENT_LENGTH'], url_scheme='https')
        else:
            app.run(host='127.0.0.1', port=args.port)
        return
    case = case_directory(root, args.case or '')
    worker_command = [sys.executable, '-B', str(Path(__file__).with_name('lotnexo_signed_analysis.py'))]
    if args.mode == 'follow':
        follow(case, worker_command)
        return
    command = [*worker_command, args.mode, str(case / 'transport')]
    if args.mode == 'submit':
        if not args.grant or not args.signature:
            parser.error('submit requires a signed zero-budget grant')
        command += ['--archive', str(case / 'originals.zip'), '--grant', str(args.grant),
                    '--signature', str(args.signature), '--revision', REVISION]
    subprocess.run(command, check=True)
    if args.mode == 'submit' and args.wait:
        follow(case, worker_command)
    elif args.mode == 'collect':
        ingest(case, case / 'transport/result/analysis-evidence.zip')


if __name__ == '__main__':
    main()
