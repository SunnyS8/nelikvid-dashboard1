from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import pandas as pd

ReadableExcel = bytes | BytesIO | BinaryIO | str | Path


RE_PERIOD = re.compile(r"Период:\s*\d{2}\.\d{2}\.\d{4}\s*-\s*(\d{2}\.\d{2}\.\d{4})")


class ParseError(ValueError):
    """Ошибка парсинга выгрузки 1С."""


def _read_excel_raw(source: ReadableExcel) -> pd.DataFrame:
    """Читает Excel без заголовков, чтобы самостоятельно найти шапку."""
    if isinstance(source, bytes):
        return pd.read_excel(BytesIO(source), header=None)
    return pd.read_excel(source, header=None)


def _clean_text(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).replace("\n", " ").strip()


def _extract_report_date(raw_df: pd.DataFrame) -> pd.Timestamp:
    """Ищет дату конца периода в служебных строках файла."""
    for row_idx in range(min(10, len(raw_df))):
        for value in raw_df.iloc[row_idx].tolist():
            text = _clean_text(value)
            match = RE_PERIOD.search(text)
            if match:
                return pd.to_datetime(match.group(1), format="%d.%m.%Y", dayfirst=True)
    raise ParseError("Не удалось определить дату конца периода в выгрузке остатков.")


def _find_row_with_terms(raw_df: pd.DataFrame, required_terms: list[str]) -> int:
    """Возвращает индекс строки, содержащей все ключевые заголовки."""
    lowered_terms = [term.lower() for term in required_terms]
    for idx in range(len(raw_df)):
        row_texts = [_clean_text(v).lower() for v in raw_df.iloc[idx].tolist()]
        if all(any(term in cell for cell in row_texts) for term in lowered_terms):
            return idx
    raise ParseError(f"Не найдена строка заголовка с терминами: {', '.join(required_terms)}")


def _find_column_index(header_values: list[object], search_text: str) -> int:
    search_text = search_text.lower()
    for idx, value in enumerate(header_values):
        if search_text in _clean_text(value).lower():
            return idx
    raise ParseError(f"Не найдена колонка: {search_text}")


def _split_stock_name(value: str) -> tuple[str, str]:
    """Разбивает строку вида 'Номенклатура, Артикул, Характеристика' на части."""
    parts = [part.strip() for part in str(value).split(",") if str(part).strip()]
    if not parts:
        return "", ""
    nomenclature = parts[0]
    characteristic = ", ".join(parts[1:]) if len(parts) > 1 else ""
    return nomenclature, characteristic


def read_sales_excel(source: ReadableExcel) -> pd.DataFrame:
    """Парсит продажи из выгрузки 1С."""
    raw_df = _read_excel_raw(source)
    header_row = _find_row_with_terms(
        raw_df,
        ["Месяц", "Бизнес-регион", "Склад", "Номенклатура", "Характеристика", "Количество", "Сумма выручки"],
    )
    headers = [_clean_text(value) or f"col_{idx}" for idx, value in enumerate(raw_df.iloc[header_row].tolist())]
    data = raw_df.iloc[header_row + 1 :].copy()
    data.columns = headers

    result = pd.DataFrame(
        {
            "sale_date": pd.to_datetime(data["Месяц"], errors="coerce", dayfirst=True),
            "business_region": data["Бизнес-регион"].map(_clean_text),
            "warehouse": data["Склад"].map(_clean_text),
            "nomenclature": data["Номенклатура"].map(_clean_text),
            "characteristic": data["Характеристика"].map(_clean_text),
            "quantity": pd.to_numeric(data["Количество"], errors="coerce").fillna(0),
            "revenue": pd.to_numeric(data["Сумма выручки"], errors="coerce").fillna(0),
        }
    )

    result = result[result["nomenclature"] != ""].copy()
    result = result[result["sale_date"].notna()].copy()
    result.reset_index(drop=True, inplace=True)
    return result


def read_stock_excel(source: ReadableExcel) -> tuple[pd.DataFrame, pd.Timestamp]:
    """Парсит остатки из выгрузки 1С и возвращает таблицу и дату отчёта."""
    raw_df = _read_excel_raw(source)
    report_date = _extract_report_date(raw_df)

    header_row = _find_row_with_terms(raw_df, ["Номенклатура", "Ед. изм.", "Конечный остаток"])
    header_values = raw_df.iloc[header_row].tolist()

    warehouse_col = 0
    item_col = _find_column_index(header_values, "Номенклатура")
    unit_col = _find_column_index(header_values, "Ед. изм.")
    ending_col = _find_column_index(header_values, "Конечный остаток")

    data = raw_df.iloc[header_row + 1 :, [warehouse_col, item_col, unit_col, ending_col]].copy()
    data.columns = ["warehouse_marker", "item_name", "unit", "ending_stock"]

    data["warehouse_marker"] = data["warehouse_marker"].map(_clean_text)
    data["item_name"] = data["item_name"].map(_clean_text)
    data["unit"] = data["unit"].map(_clean_text)
    data["ending_stock"] = pd.to_numeric(data["ending_stock"], errors="coerce")

    warehouse_rows = data["warehouse_marker"].ne("") & data["item_name"].eq("")
    data["warehouse"] = data["warehouse_marker"].where(warehouse_rows).ffill()

    detail_rows = data["item_name"].ne("") & data["warehouse"].ne("")
    detail = data.loc[detail_rows].copy()
    detail[["nomenclature", "characteristic"]] = detail["item_name"].apply(
        lambda value: pd.Series(_split_stock_name(value))
    )

    result = pd.DataFrame(
        {
            "business_region": detail["warehouse"],
            "warehouse": detail["warehouse"],
            "nomenclature": detail["nomenclature"].map(_clean_text),
            "characteristic": detail["characteristic"].map(_clean_text),
            "ending_stock": detail["ending_stock"].fillna(0),
        }
    )

    result = result[result["nomenclature"] != ""].copy()
    result = result[result["ending_stock"].fillna(0) > 0].copy()
    result.reset_index(drop=True, inplace=True)
    return result, report_date
