from __future__ import annotations

from io import BytesIO
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from app.services.nelikvid import (
    build_chart_data,
    build_warehouse_cards,
    calculate_nelikvid,
    calculate_totals,
    export_report_to_excel,
)
from app.services.parser import ParseError, read_sales_excel, read_stock_excel

app = FastAPI(title="Дашборд неликвидов")
templates = Jinja2Templates(directory="app/templates")

# Простое in-memory хранилище исходных файлов для повторного расчёта /download.
CALCULATION_CACHE: dict[str, dict[str, Any]] = {}


def build_report(stock_bytes: bytes, sales_bytes: bytes, threshold_days: int) -> dict[str, Any]:
    stock_df, report_date = read_stock_excel(stock_bytes)
    sales_df = read_sales_excel(sales_bytes)
    result_df = calculate_nelikvid(stock_df, sales_df, report_date, threshold_days)
    totals = calculate_totals(result_df)
    warehouse_cards = build_warehouse_cards(result_df)
    chart_data = build_chart_data(result_df)

    table_rows = []
    for row in result_df.to_dict(orient="records"):
        table_rows.append(
            {
                "brand": row["brand"],
                "article": row["article"],
                "characteristic": row["parsed_characteristic"],
                "warehouse": row["warehouse"],
                "ending_stock": round(float(row["ending_stock"]), 2),
                "last_sell_date": row["last_sell_date"].strftime("%d.%m.%Y") if row.get("last_sell_date") and str(row["last_sell_date"]) != "NaT" else "—",
                "days_without_sales": "—" if row.get("days_without_sales") != row.get("days_without_sales") else int(row["days_without_sales"]),
                "category": row["category"],
                "is_nelikvid": bool(row["is_nelikvid"]),
            }
        )

    return {
        "report_date": report_date.strftime("%d.%m.%Y"),
        "threshold_days": threshold_days,
        "totals": totals,
        "warehouse_cards": warehouse_cards,
        "chart_data": chart_data,
        "table_rows": table_rows,
        "result_df": result_df,
    }


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "request": request,
            "threshold_days": 180,
            "results": None,
            "error": None,
            "download_token": None,
        },
    )


@app.post("/calculate", response_class=HTMLResponse)
async def calculate(
    request: Request,
    file_stock: UploadFile = File(...),
    file_sales: UploadFile = File(...),
    threshold_days: int = Form(180),
) -> HTMLResponse:
    try:
        stock_bytes = await file_stock.read()
        sales_bytes = await file_sales.read()
        report = build_report(stock_bytes, sales_bytes, threshold_days)
        token = str(uuid4())
        CALCULATION_CACHE[token] = {
            "stock_bytes": stock_bytes,
            "sales_bytes": sales_bytes,
            "threshold_days": threshold_days,
        }

        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "request": request,
                "threshold_days": threshold_days,
                "results": report,
                "error": None,
                "download_token": token,
            },
        )
    except ParseError as exc:
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "request": request,
                "threshold_days": threshold_days,
                "results": None,
                "error": str(exc),
                "download_token": None,
            },
            status_code=400,
        )
    except Exception as exc:  # noqa: BLE001 - для быстрого прототипа показываем понятную ошибку.
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "request": request,
                "threshold_days": threshold_days,
                "results": None,
                "error": f"Ошибка обработки файлов: {exc}",
                "download_token": None,
            },
            status_code=500,
        )


@app.get("/download")
async def download(token: str) -> Response:
    cached = CALCULATION_CACHE.get(token)
    if not cached:
        return Response(content="Не найдены данные расчёта. Сначала выполните расчёт заново.", status_code=404)

    report = build_report(cached["stock_bytes"], cached["sales_bytes"], int(cached["threshold_days"]))
    excel_bytes = export_report_to_excel(
        report["result_df"],
        threshold_days=int(cached["threshold_days"]),
        report_date=report["result_df"]["report_date"].iloc[0],
    )

    headers = {
        "Content-Disposition": 'attachment; filename="nelikvid_dashboard.xlsx"'
    }
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )
