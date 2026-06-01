from __future__ import annotations

import re
from io import BytesIO
from typing import Any

import pandas as pd

KNOWN_BRANDS = [
    "Classic",
    "IDEAL",
    "Premium",
    "EVO",
    "Legend",
    "Prestige",
    "Standart",
    "Standard",
    "Formula",
    "Evolution",
    "Color",
    "Clouds",
    "Trend",
    "Art",
    "Galaxy",
    "Space",
    "Цветная",
]

CATEGORY_ORDER = [
    "0–90 дней",
    "91–180 дней",
    "181–365 дней",
    ">365 дней",
    "Никогда не продавалось",
]

RE_SIZE = re.compile(r"(\d+[\.,]\d+)\s*м?\s*\((\d+)\)\s*(?:-\s*(\d+))?", re.IGNORECASE)


def clean_text(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()



def _normalize_article(article: str) -> str:
    article = clean_text(article)
    article = article.replace("_", " ")
    article = re.sub(r"\s+", " ", article)
    return article.strip(" ,")



def _normalize_characteristic(text: str) -> str:
    text = clean_text(text).replace(",", ".")
    match = RE_SIZE.search(text)
    if match:
        width = match.group(1)
        length = match.group(2)
        suffix = f" - {match.group(3)}" if match.group(3) else ""
        return f"{width} {length}{suffix}"
    return text



def _extract_brand(nomenclature: str, characteristic: str) -> str:
    source = f"{nomenclature} {characteristic}"
    for brand in sorted(KNOWN_BRANDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(brand)}\b", source, flags=re.IGNORECASE):
            return brand

    tokens = re.findall(r"[A-Za-zА-Яа-яЁё]+", source)
    stopwords = {"пленка", "пвх", "мат", "лак", "сатин", "для", "подрозетников", "артикул", "арт", "код"}
    candidates = [token for token in tokens if token.lower() not in stopwords]
    if candidates:
        return candidates[0]
    return "Без бренда"


def _extract_article(nomenclature: str, characteristic: str) -> str:
    characteristic = clean_text(characteristic)
    nomenclature = clean_text(nomenclature)

    if characteristic:
        article_match = re.search(
            r"(?:арт(?:икул)?|article|арт|№|No\.?|код)[:\s]*([A-Za-z0-9\-_/]+)",
            characteristic,
            flags=re.IGNORECASE,
        )
        if article_match:
            return article_match.group(1)

        if "," in characteristic:
            candidate = characteristic.split(",")[0].strip()
            if candidate:
                return candidate

        candidate = re.match(r"([A-Za-z0-9\-_/]+)", characteristic)
        if candidate:
            return candidate.group(1)

    nomenclature_tokens = re.split(r"[\s,;]+", nomenclature)
    if len(nomenclature_tokens) > 1:
        return nomenclature_tokens[1]

    return nomenclature


def parse_item_parts(nomenclature: str, characteristic: str) -> dict[str, str]:
    nomenclature = clean_text(nomenclature)
    characteristic = clean_text(characteristic)

    brand = _extract_brand(nomenclature, characteristic)
    article = _extract_article(nomenclature, characteristic)
    article = _normalize_article(article)
    article = re.sub(r"\bcold\b", "", article, flags=re.IGNORECASE).strip()
    article = re.sub(r"\s+", " ", article)

    normalized_characteristic = _normalize_characteristic(characteristic or nomenclature)
    key = "|".join(
        [
            brand.lower(),
            article.lower(),
            normalized_characteristic.lower(),
        ]
    )

    return {
        "brand": brand,
        "article": article or nomenclature,
        "parsed_characteristic": normalized_characteristic,
        "key": key,
    }



def enrich_with_key(df: pd.DataFrame) -> pd.DataFrame:
    """Добавляет бренд, артикул, характеристику и ключ номенклатуры."""
    enriched = df.copy()
    parsed = enriched.apply(
        lambda row: parse_item_parts(row.get("nomenclature", ""), row.get("characteristic", "")),
        axis=1,
        result_type="expand",
    )
    parsed.columns = ["brand", "article", "parsed_characteristic", "key"]
    return pd.concat([enriched.reset_index(drop=True), parsed.reset_index(drop=True)], axis=1)



def categorize_days(days: float | int | None) -> str:
    if pd.isna(days):
        return "Никогда не продавалось"
    if days <= 90:
        return "0–90 дней"
    if days <= 180:
        return "91–180 дней"
    if days <= 365:
        return "181–365 дней"
    return ">365 дней"



def calculate_nelikvid(stock_df: pd.DataFrame, sales_df: pd.DataFrame, report_date: pd.Timestamp, threshold_days: int) -> pd.DataFrame:
    """Строит детализированную таблицу по остаткам и последним продажам."""
    stock = enrich_with_key(stock_df)
    sales = enrich_with_key(sales_df)

    last_sales = (
        sales.groupby("key", dropna=False, as_index=False)["sale_date"]
        .max()
        .rename(columns={"sale_date": "last_sell_date"})
    )

    result = stock.merge(last_sales, on="key", how="left")
    result["report_date"] = pd.to_datetime(report_date)
    result["days_without_sales"] = (result["report_date"] - result["last_sell_date"]).dt.days
    result["category"] = result["days_without_sales"].apply(categorize_days)
    result["is_nelikvid"] = result["last_sell_date"].isna() | (result["days_without_sales"] > int(threshold_days))

    result["ending_stock"] = pd.to_numeric(result["ending_stock"], errors="coerce").fillna(0)
    result = result.sort_values(["is_nelikvid", "days_without_sales", "warehouse", "brand"], ascending=[False, False, True, True])
    result.reset_index(drop=True, inplace=True)
    return result



def calculate_totals(result_df: pd.DataFrame) -> dict[str, Any]:
    total_stock = float(result_df["ending_stock"].sum())
    nelikvid_sum = float(result_df.loc[result_df["is_nelikvid"], "ending_stock"].sum())
    share = (nelikvid_sum / total_stock * 100) if total_stock else 0.0
    return {
        "total_stock": round(total_stock, 2),
        "nelikvid_sum": round(nelikvid_sum, 2),
        "nelikvid_share": round(share, 2),
        "rows_count": int(len(result_df)),
        "nelikvid_rows_count": int(result_df["is_nelikvid"].sum()),
    }


def build_warehouse_cards(result_df: pd.DataFrame) -> list[dict[str, Any]]:
    warehouse_totals = result_df.groupby("warehouse")["ending_stock"].sum().sort_values(ascending=False)
    warehouse_counts = result_df.groupby("warehouse").size()
    nelikvid_totals = result_df[result_df["is_nelikvid"]].groupby("warehouse")["ending_stock"].sum()

    cards: list[dict[str, Any]] = []
    for warehouse, total in warehouse_totals.items():
        nelikvid_total = float(nelikvid_totals.get(warehouse, 0.0))
        share = round((nelikvid_total / float(total) * 100) if total else 0.0, 1)
        cards.append(
            {
                "warehouse": warehouse,
                "total_stock": round(float(total), 2),
                "nelikvid_stock": round(nelikvid_total, 2),
                "nelikvid_share": share,
                "items_count": int(warehouse_counts.get(warehouse, 0)),
            }
        )
    return cards


def build_chart_data(result_df: pd.DataFrame) -> dict[str, Any]:
    category_summary = (
        result_df.groupby("category")["ending_stock"]
        .sum()
        .reindex(CATEGORY_ORDER, fill_value=0)
        .reset_index()
    )
    warehouse_summary = (
        result_df.groupby("warehouse")["ending_stock"]
        .sum()
        .sort_values(ascending=False)
        .reset_index()
    )
    top_brands = (
        result_df[result_df["is_nelikvid"]]
        .groupby("brand")["ending_stock"]
        .sum()
        .sort_values(ascending=False)
        .head(8)
        .reset_index()
    )
    return {
        "warehouseStock": warehouse_summary.to_dict(orient="records"),
        "categoryDistribution": category_summary.to_dict(orient="records"),
        "topBrandNelikvid": top_brands.to_dict(orient="records"),
    }


def build_summary_sections(result_df: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    """Готовит несколько сводных блоков для листа Excel 'Сводная'."""
    warehouses = sorted(result_df["warehouse"].dropna().unique().tolist())

    total_by_warehouse = result_df.groupby("warehouse")["ending_stock"].sum().reindex(warehouses, fill_value=0)
    count_by_warehouse = result_df.groupby("warehouse").size().reindex(warehouses, fill_value=0)
    nelikvid_by_warehouse = (
        result_df[result_df["is_nelikvid"]]
        .groupby("warehouse")["ending_stock"]
        .sum()
        .reindex(warehouses, fill_value=0)
    )

    totals_table = pd.DataFrame(
        [total_by_warehouse, count_by_warehouse, nelikvid_by_warehouse],
        index=["Сумма остатка", "Кол-во позиций", "Неликвид сумма"],
    )

    category_table = pd.pivot_table(
        result_df,
        index="category",
        columns="warehouse",
        values="ending_stock",
        aggfunc="sum",
        fill_value=0,
    ).reindex(CATEGORY_ORDER, fill_value=0)

    brand_table = pd.pivot_table(
        result_df,
        index="brand",
        columns="warehouse",
        values="ending_stock",
        aggfunc="sum",
        fill_value=0,
    ).sort_index()

    return [
        ("Итоги по складам", totals_table),
        ("По категориям", category_table),
        ("По брендам", brand_table),
    ]



def export_report_to_excel(result_df: pd.DataFrame, threshold_days: int, report_date: pd.Timestamp) -> bytes:
    """Формирует Excel-файл со сводной и детализацией."""
    export_df = result_df.copy()
    export_df["report_date"] = pd.to_datetime(export_df["report_date"]).dt.strftime("%d.%m.%Y")
    export_df["last_sell_date"] = pd.to_datetime(export_df["last_sell_date"]).dt.strftime("%d.%m.%Y")
    export_df["days_without_sales"] = export_df["days_without_sales"].astype("Int64")

    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        export_df.rename(
            columns={
                "brand": "Бренд",
                "article": "Артикул",
                "parsed_characteristic": "Характеристика",
                "warehouse": "Склад",
                "business_region": "Бизнес-регион",
                "ending_stock": "Остаток",
                "last_sell_date": "Последняя продажа",
                "days_without_sales": "Дни без продаж",
                "category": "Категория",
                "is_nelikvid": f"Неликвид > {threshold_days} дней",
                "report_date": "Дата отчёта",
            }
        ).to_excel(writer, sheet_name="Детализация", index=False)

        sheet = writer.book.create_sheet("Сводная")
        writer.sheets["Сводная"] = sheet
        sheet["A1"] = f"Дата отчёта: {pd.to_datetime(report_date).strftime('%d.%m.%Y')}"
        sheet["A2"] = f"Порог неликвида: {threshold_days} дней"

        current_row = 4
        for title, table in build_summary_sections(result_df):
            sheet.cell(row=current_row, column=1, value=title)
            current_row += 1
            table.to_excel(writer, sheet_name="Сводная", startrow=current_row - 1)
            current_row += len(table.index) + 3

    output.seek(0)
    return output.getvalue()
