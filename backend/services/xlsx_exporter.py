from __future__ import annotations
import csv
import io
import re
XLSX_MEDIA_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
_INT_RE = re.compile('^-?\\d+$')
_FLOAT_RE = re.compile('^-?\\d+\\.\\d+$')
_URL_RE = re.compile('^https?://\\S+$')
_BOLD_FIRST_CELLS = ('Address', 'County', 'Valuation summary')
_MIN_COL_WIDTH = 8
_MAX_COL_WIDTH = 44

def _coerce(cell: str):
    if cell == '':
        return None
    if _INT_RE.match(cell):
        if cell.startswith('0') and len(cell) > 1:
            return cell
        if cell.startswith('-0') and len(cell) > 2:
            return cell
        return int(cell)
    if _FLOAT_RE.match(cell):
        return float(cell)
    return cell

def xlsx_bytes_from_csv_text(csv_text: str, *, sheet_title: str='Market Intelligence Export') -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    rows = list(csv.reader(io.StringIO(csv_text)))
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    bold = Font(bold=True)
    link_font = Font(color='0563C1', underline='single')
    col_widths: dict[int, int] = {}
    for r_idx, row in enumerate(rows, start=1):
        is_header_row = bool(row) and row[0] in _BOLD_FIRST_CELLS
        for c_idx, raw in enumerate(row, start=1):
            cell = ws.cell(row=r_idx, column=c_idx)
            if isinstance(raw, str) and _URL_RE.match(raw):
                cell.value = 'View'
                cell.hyperlink = raw
                cell.font = link_font
                display_len = 6
            else:
                cell.value = _coerce(raw)
                display_len = len(raw)
                if is_header_row:
                    cell.font = bold
            if display_len > col_widths.get(c_idx, 0):
                col_widths[c_idx] = display_len
    for c_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(c_idx)].width = max(_MIN_COL_WIDTH, min(_MAX_COL_WIDTH, width + 2))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
