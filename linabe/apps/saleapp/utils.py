# utils.py
from django.template.loader import render_to_string
from weasyprint import HTML, CSS
from io import StringIO, BytesIO
from django.conf import settings
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Font, PatternFill
from PIL import Image as PILImage
from decimal import Decimal
import os
import csv

def logistics_display(value):
    """Texto de package, volume o weight para el PDF: sin ceros decimales sobrantes; '—' si no hay dato."""
    if value is None:
        return '—'
    if isinstance(value, Decimal):
        # 'f' evita la notación científica de normalize() (p.ej. 1E+1)
        return format(value.normalize(), 'f')
    return str(value)


def render_order_pdf(order, print_images='', public=False):
    """
    Genera el PDF de la orden.
    print_images: solo '1' incluye las fotos (leídas del disco); cualquier otro valor las omite.
    public: omite los datos de contacto del cliente (enlace público).
    """
    logo_path = os.path.join(settings.STATICFILES_DIRS[0], 'images', 'logo.png')
    logo_url = f'file://{logo_path}'

    # Nunca se usa el valor recibido como ruta: evita que WeasyPrint lea URLs arbitrarias
    if str(print_images).strip() == '1':
        print_images = f"file://{os.path.join(settings.MEDIA_ROOT, 'fotos')}"
    else:
        print_images = ''

    styles = CSS(settings.STATICFILES_DIRS[0] + '/css/bootstrap.min.css')

    items = []

    for item in order.items.all():
        item.line_total = round(item.quantity * item.price, 2)
        item.package_display = logistics_display(item.package)
        item.volume_display = logistics_display(item.volume)
        item.weight_display = logistics_display(item.weight)

        items.append(item)

    created_by = order.created_by

    # Renderizar la plantilla HTML con los datos de la orden
    html_string = render_to_string('saleapp/order_pdf.html', {
        'order': order,
        'order_date': order.modified_at.strftime('%Y-%m-%d %H:%M:%S'),
        'items': items,
        'logo_url': logo_url,
        'print_images': print_images,
        'public': public,
        'created_by_name': created_by.get_full_name() if created_by else '',
        'created_by_email': created_by.email if created_by else '',
    })

    # Crear un objeto BytesIO para almacenar el PDF
    pdf_file = BytesIO()

    # Generar el PDF a partir del HTML utilizando WeasyPrint
    # WeasyPrint requiere que el HTML esté en formato UTF-8
    # y que se especifique el encoding al escribir el PDF
    HTML(string=html_string).write_pdf(target=pdf_file, stylesheets=[styles])
    pdf_file.seek(0)
    return pdf_file


def render_order_csv(order, mode="short", encoding="utf-8"):
    """
    encoding: codec de Python (SaleAppSettings.CsvEncoding): utf-8, utf-8-sig (con BOM) o cp1252.
    Los caracteres que no existen en la codificación elegida se sustituyen por '?'.
    """
    buffer = StringIO()
    writer = csv.writer(buffer)

    if mode == "full":
        # Cabecera completa
        writer.writerow(['ORDERID', 'DATE', 'SKU', 'Description', 'Quantity', 'Price', 'Amount'])

        # Filas completas
        for item in order.items.all():
            writer.writerow([
                order.id,
                order.modified_at.strftime('%Y-%m-%d %H:%M:%S'),
                item.sku,
                item.name,
                item.quantity,
                item.price,
                round(item.quantity * item.price, 2)
            ])

        # Opcional: resumen final
        writer.writerow([])
        writer.writerow(['Total', '', '', '', '', '', order.total])
    else:
        # Cabecera reducida
        # writer.writerow(['SKU', 'Quantity', 'Price'])

        # Filas reducidas
        for item in order.items.all():
            writer.writerow([
                item.sku,
                item.quantity,
                item.price
            ])

    # Convertir a BytesIO para descargar o enviar por email
    csv_bytes = BytesIO(buffer.getvalue().encode(encoding, errors='replace'))
    buffer.close()
    csv_bytes.seek(0)
    return csv_bytes


# Tamaño máximo (px) de las imágenes incrustadas en el Excel
XLSX_IMG_SIZE = (120, 120)


def _xlsx_image(sku):
    """
    Devuelve la foto del sku reducida como imagen de openpyxl,
    o None si no existe o no se puede leer.
    """
    path = os.path.join(settings.MEDIA_ROOT, 'fotos', f'{sku}.jpg')

    if not os.path.isfile(path):
        return None

    try:
        with PILImage.open(path) as img:
            img = img.convert('RGB')
            img.thumbnail(XLSX_IMG_SIZE)
            buffer = BytesIO()
            img.save(buffer, format='JPEG', quality=85)
        buffer.seek(0)
        return XLImage(buffer)
    except Exception:
        return None


# Alto del logo (px) y filas (20px c/u por defecto) que se reservan para él
XLSX_LOGO_HEIGHT = 70
XLSX_LOGO_ROWS = 4


def _xlsx_logo():
    """Devuelve el logo de la empresa como imagen de openpyxl, o None si no está disponible."""
    path = os.path.join(settings.STATICFILES_DIRS[0], 'images', 'logo.png')

    if not os.path.isfile(path):
        return None

    try:
        with PILImage.open(path) as img:
            img = img.convert('RGBA')
            img.thumbnail((XLSX_LOGO_HEIGHT * 4, XLSX_LOGO_HEIGHT))
            buffer = BytesIO()
            img.save(buffer, format='PNG')
        buffer.seek(0)
        return XLImage(buffer)
    except Exception:
        return None


def render_order_xlsx(order, print_images=True, public=False):
    """public: omite los datos de contacto del cliente (enlace público)."""
    wb = Workbook()
    ws = wb.active
    ws.title = f'Order {order.id}'

    bold = Font(bold=True)
    header_fill = PatternFill('solid', fgColor='A6EFFE')
    money = '#,##0.00'

    # Logo en la parte superior (se reservan filas para que no tape el encabezado)
    logo = _xlsx_logo()
    if logo:
        ws.add_image(logo, 'A1')
        for _ in range(XLSX_LOGO_ROWS):
            ws.append([])

    # Encabezado de la orden
    created_by = order.created_by
    info = [
        ('Order #', order.id),
        ('Date', order.modified_at.strftime('%Y-%m-%d %H:%M:%S')),
        ('Customer', (order.customer_name or '') if public
            else f'{order.customer_id} {order.customer_name or ""}'.strip()),
    ]
    if not public:
        info += [
            ('e-mail', order.sendto),
            ('Phone', order.customer_cel),
        ]
    info += [
        ('Seller', created_by.get_full_name() if created_by else ''),
        ('Status', order.get_status_display()),
        ('Delivery To', order.delivery_to),
        ('Carrier Tag', order.carrier_tag),
    ]
    for label, value in info:
        ws.append([label, value])
        ws.cell(row=ws.max_row, column=1).font = bold

    ws.append([])

    # Tabla de items
    columns = ['Image', 'SKU', 'Description', 'Package', 'Volume', 'Weight', 'Qty', 'Price', 'Amount']
    if not print_images:
        columns = columns[1:]

    ws.append(columns)
    header_row = ws.max_row
    for cell in ws[header_row]:
        cell.font = bold
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')

    offset = 1 if print_images else 0
    first_row = header_row + 1

    for item in order.items.all():
        values = [item.sku, item.name, item.package, item.volume, item.weight,
                  item.quantity, item.price, round(item.quantity * item.price, 2)]
        ws.append([None] * offset + values)
        row = ws.max_row

        for col in range(1, len(columns) + 1):
            ws.cell(row=row, column=col).alignment = Alignment(vertical='center', wrap_text=True)
        ws.cell(row=row, column=offset + 4).number_format = '#,##0.0000'
        ws.cell(row=row, column=offset + 5).number_format = money
        ws.cell(row=row, column=offset + 7).number_format = money
        ws.cell(row=row, column=offset + 8).number_format = money

        if print_images:
            img = _xlsx_image(item.sku)
            if img:
                ws.add_image(img, f'A{row}')
                # Alto de fila en puntos (1px ≈ 0.75pt)
                ws.row_dimensions[row].height = img.height * 0.75 + 4

    last_row = ws.max_row

    # Total
    ws.append([])
    ws.append([None] * (offset + 6) + ['Total', order.total])
    total_row = ws.max_row
    ws.cell(row=total_row, column=offset + 7).font = bold
    ws.cell(row=total_row, column=offset + 8).font = bold
    ws.cell(row=total_row, column=offset + 8).number_format = money

    # Formato de hoja
    widths = [18, 45, 10, 12, 12, 8, 12, 14]
    if print_images:
        widths = [XLSX_IMG_SIZE[0] / 7 + 2] + widths  # ancho en caracteres (~7px c/u)
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + idx)].width = width

    ws.freeze_panes = f'A{first_row}'
    if last_row >= first_row:
        ws.auto_filter.ref = f'A{header_row}:{chr(64 + len(columns))}{last_row}'

    xlsx_file = BytesIO()
    wb.save(xlsx_file)
    xlsx_file.seek(0)
    return xlsx_file
