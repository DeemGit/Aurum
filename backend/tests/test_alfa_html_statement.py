"""Alfa-Bank operation-history HTML → Alfa CSV (alfabank preset)."""
from datetime import date
from pathlib import Path

from app.services.alfa_html_statement import (
    convert_alfa_html_to_csv,
    parse_alfa_html,
    parse_data_date,
    parse_operation_time_attr,
    parse_section_date,
)

FIXTURE = (Path(__file__).parent / "fixtures" / "alfa_history_snippet.html").read_text(encoding="utf-8")
TODAY = date(2026, 11, 6)


def test_parse_data_date_iso_with_offset():
    assert parse_data_date("2026-11-06T12:12:58.658+0300") == date(2026, 11, 6)
    assert parse_data_date("2026-11-05T08:24:49.325+03:00") == date(2026, 11, 5)


def test_parse_section_date_relative_and_named():
    assert parse_section_date("сегодня", TODAY) == date(2026, 11, 6)
    assert parse_section_date("вчера, 5 ноября", TODAY) == date(2026, 11, 5)
    assert parse_section_date("среда, 4 ноября", TODAY) == date(2026, 11, 4)
    assert parse_section_date("4 ноября", date(2026, 1, 10)) == date(2025, 11, 4)


def test_parse_alfa_html_skips_banner_keeps_bonus_and_footer():
    ops = parse_alfa_html(FIXTURE, today=TODAY)
    assert [op.merchant for op in ops] == [
        "Вячеслав Т.",
        "6е",
        "CP  BUNGLYBOO",
        "FOBIYA.BAUMANKA",
        "Пополнение из другого банка через СБП",
    ]
    assert all("расходы" not in op.merchant.casefold() for op in ops)

    # Same-day ops get synthetic seconds so import_hash stays unique.
    assert ops[0].operation_date == "06.11.2026 00:00:00"
    assert ops[1].operation_date == "06.11.2026 00:00:01"
    assert ops[0].amount == "3800.00"
    assert ops[0].direction == "Списание"
    assert ops[0].category == "Переводы · СБП · Сбербанк"
    assert ops[0].comment == "Перевод денежных средств"

    assert ops[2].operation_date == "05.11.2026 00:00:00"
    assert ops[2].amount == "7458.75"
    assert ops[2].direction == "Пополнение"
    assert ops[2].category == "Пополнения"

    assert ops[3].operation_date == "04.11.2026 00:00:00"
    assert ops[4].operation_date == "04.11.2026 00:00:01"
    assert ops[3].amount == "5950.00"
    assert ops[3].direction == "Списание"
    assert ops[3].bonus_value == "+767"
    assert ops[3].category == "Активный отдых"

    assert ops[4].direction == "Пополнение"
    assert ops[4].comment == "Запрос денежных средств Me2Me"


def test_convert_csv_has_alfabank_detectable_headers():
    csv_text, count = convert_alfa_html_to_csv(FIXTURE, today=TODAY)
    assert count == 5
    header = csv_text.splitlines()[0]
    assert "operationDate" in header
    assert "transactionDate" in header
    assert "amount" in header
    assert "type" in header
    assert "merchant" in header
    assert "Списание" in csv_text
    assert "Пополнение" in csv_text
    assert "Выполнен" in csv_text
    assert "Все ваши расходы" not in csv_text


def test_fallback_labels_without_data_date():
    html = """
    <section data-test-id="operations-history">
      <div>
        <span>сегодня</span>
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Cafe</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>100<span>,00 ₽</span></span></div>
        </button>
      </div>
      <div>
        <span>вчера</span>
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Refund</div>
          <span data-test-id="transaction-category-name">Пополнения</span>
          <div data-test-id="transaction-status">+<span>50<span>,00 ₽</span></span></div>
        </button>
      </div>
    </section>
    """
    ops = parse_alfa_html(html, today=TODAY)
    assert len(ops) == 2
    assert ops[0].operation_date == "06.11.2026 00:00:00"
    assert ops[0].direction == "Списание"
    assert ops[1].operation_date == "05.11.2026 00:00:00"
    assert ops[1].direction == "Пополнение"


def test_same_day_duplicate_merchant_gets_distinct_times():
    """Without synthetic seconds, identical same-day rows would share import_hash."""
    html = """
    <section data-test-id="operations-history">
      <div data-date="2026-11-06T12:00:00.000+0300">
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Cafe</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>100<span>,00 ₽</span></span></div>
        </button>
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Cafe</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>100<span>,00 ₽</span></span></div>
        </button>
      </div>
    </section>
    """
    ops = parse_alfa_html(html, today=TODAY)
    assert len(ops) == 2
    assert ops[0].merchant == ops[1].merchant == "Cafe"
    assert ops[0].amount == ops[1].amount == "100.00"
    assert ops[0].operation_date == "06.11.2026 00:00:00"
    assert ops[1].operation_date == "06.11.2026 00:00:01"
    csv_text, count = convert_alfa_html_to_csv(html, today=TODAY)
    assert count == 2
    assert "06.11.2026 00:00:00" in csv_text
    assert "06.11.2026 00:00:01" in csv_text


def test_parse_alfa_html_skips_declined_operations():
    """Bank UI marks declined payments with footer «Операция отклонена…»."""
    html = """
    <section data-test-id="operations-history">
      <div data-date="2026-11-06T12:00:00.000+0300">
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Учи.ру</div>
          <span data-test-id="transaction-category-name">Образование</span>
          <div data-test-id="transaction-status">-<span>3992<span>,00 ₽</span></span></div>
          <footer data-test-id="operation-cell-footer">
            Операция отклонена. Проверьте, достаточно ли денег на карте, и повторите попытку
          </footer>
        </button>
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Детский мир</div>
          <span data-test-id="transaction-category-name">Детские товары</span>
          <div data-test-id="transaction-status">-<span>1622<span>,40 ₽</span></span></div>
        </button>
      </div>
    </section>
    """
    ops = parse_alfa_html(html, today=TODAY)
    assert len(ops) == 1
    assert ops[0].merchant == "Детский мир"
    assert ops[0].amount == "1622.40"
    assert all("отклонена" not in (op.comment or "").casefold() for op in ops)


def test_parse_operation_time_attr():
    assert parse_operation_time_attr("23:21") == (23, 21, 0)
    assert parse_operation_time_attr("8:05") == (8, 5, 0)
    assert parse_operation_time_attr("08:05:09") == (8, 5, 9)
    assert parse_operation_time_attr("") is None
    assert parse_operation_time_attr("25:00") is None
    assert parse_operation_time_attr("12:60") is None


def test_data_operation_time_uses_real_clock():
    html = """
    <section data-test-id="operations-history">
      <div data-date="2026-12-01T23:21:51.408+0300">
        <button data-test-id="operation-cell" data-operation-time="23:21">
          <div data-test-id="title-text_content">Перевод</div>
          <span data-test-id="transaction-category-name">Между своими счетами</span>
          <div data-test-id="transaction-status">-<span>500<span>,00 ₽</span></span></div>
        </button>
        <button data-test-id="operation-cell" data-operation-time="15:40">
          <div data-test-id="title-text_content">Face Fit</div>
          <span data-test-id="transaction-category-name">Красота</span>
          <div data-test-id="transaction-status">-<span>15800<span>,00 ₽</span></span></div>
        </button>
        <button data-test-id="operation-cell">
          <div data-test-id="title-text_content">Cafe</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>100<span>,00 ₽</span></span></div>
        </button>
      </div>
    </section>
    """
    ops = parse_alfa_html(html, today=TODAY)
    assert len(ops) == 3
    assert ops[0].operation_date == "01.12.2026 23:21:00"
    assert ops[1].operation_date == "01.12.2026 15:40:00"
    # Unstamped row still gets synthetic midnight ordinal.
    assert ops[2].operation_date == "01.12.2026 00:00:00"


def test_data_operation_time_same_minute_bumps_seconds():
    html = """
    <section data-test-id="operations-history">
      <div data-date="2026-12-01T23:21:51.408+0300">
        <button data-test-id="operation-cell" data-operation-time="23:21">
          <div data-test-id="title-text_content">A</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>100<span>,00 ₽</span></span></div>
        </button>
        <button data-test-id="operation-cell" data-operation-time="23:21">
          <div data-test-id="title-text_content">B</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>200<span>,00 ₽</span></span></div>
        </button>
        <button data-test-id="operation-cell" data-operation-time="23:21:05">
          <div data-test-id="title-text_content">C</div>
          <span data-test-id="transaction-category-name">Кафе</span>
          <div data-test-id="transaction-status">-<span>300<span>,00 ₽</span></span></div>
        </button>
      </div>
    </section>
    """
    ops = parse_alfa_html(html, today=TODAY)
    assert [op.operation_date for op in ops] == [
        "01.12.2026 23:21:00",
        "01.12.2026 23:21:01",
        "01.12.2026 23:21:05",
    ]
