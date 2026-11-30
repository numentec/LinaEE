import json
import os
import re
import secrets
from django.conf import settings
from django.db import connections
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from django.http import HttpResponse
from .utils import render_order_pdf, render_order_csv, render_order_xlsx

from rest_framework import viewsets
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework import authentication, permissions
from rest_framework.filters import SearchFilter, OrderingFilter
from rest_framework.decorators import action
from rest_framework.throttling import ScopedRateThrottle
from ..core.models import SQLQuery
from ..core.views import CommonViewSet
from ..core.permissions import HasConfigAccess
from .models import ExtOrderMaster, ExtOrderItem, SaleAppSettings
from .serializers import (
    ExtOrderMasterSerializer,
    ExtOrderMasterOnlySerializer,
    ExtOrderItemSerializer,
    SaleAppSettingsSerializer,
    PublicOrderSerializer,
)

from celery.result import AsyncResult
from .tasks import task_send_welcome_email
from django.http import JsonResponse # (Replace with APIView)

from .tasks import send_order_email
from .pagination_utils import paginate_stored_procedure_results


STOCK_FILTER_FIELDS = ('instock', 'intransit', 'infuture')
# Text filters match by "contains"; list filters match the selected values exactly.
TEXT_FILTER_FIELDS = ('size', 'color', 'acabado')
LIST_FILTER_FIELDS = ('sizes', 'colors', 'acabados')
TEXT_FILTER_MAX_LENGTH = 50
SKU_PREFIX_MAX_LENGTH = 50
# Sent to Oracle as one 4000-byte-limited string, hence the tight limits.
DESCRIPTION_FILTER_DELIMITER = '\x1e'
DESCRIPTION_FILTER_MAX_ITEMS = 30
DESCRIPTION_FILTER_MAX_LENGTH = 100
DESCRIPTION_FILTER_MAX_BYTES = 3500
SUGGEST_MIN_LENGTH = 2
SUGGEST_VISTA = 41
SUGGEST_FIELDS = ('descrip', 'size', 'color', 'acabado')
BRANDS_LIST_PATTERN = re.compile(r'[\w\-]+(,[\w\-]+)*')
STOCK_FILTER_OPERATORS = {
    'eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'between'
}


def parse_text_filters(query_params):
    filters = {}

    for field in TEXT_FILTER_FIELDS:
        value = str(query_params.get(field, '')).strip()
        if len(value) > TEXT_FILTER_MAX_LENGTH:
            raise ValueError(
                f'{field}: must have at most '
                f'{TEXT_FILTER_MAX_LENGTH} characters'
            )
        filters[field] = value or None

    return filters


def parse_description_text(query_params):
    value = str(query_params.get('descrip_text', '')).strip()
    if len(value) > TEXT_FILTER_MAX_LENGTH:
        raise ValueError(
            f'descrip_text: must have at most '
            f'{TEXT_FILTER_MAX_LENGTH} characters'
        )
    return value or None


def parse_sku_prefix(query_params):
    value = str(query_params.get('sku_prefix', '')).strip()
    if len(value) > SKU_PREFIX_MAX_LENGTH:
        raise ValueError(
            f'sku_prefix: must have at most '
            f'{SKU_PREFIX_MAX_LENGTH} characters'
        )
    return value or None


def parse_list_filter(query_params, key):
    """Parses a JSON list of exact values into a CHR(30)-delimited string."""
    raw = str(query_params.get(key, '')).strip()
    if not raw:
        return None

    try:
        values = json.loads(raw)
    except ValueError:
        raise ValueError(f'{key}: must be a JSON list of texts')
    if not isinstance(values, list) or not all(
        isinstance(value, str) for value in values
    ):
        raise ValueError(f'{key}: must be a JSON list of texts')

    # Values are matched exactly, so they are kept as received.
    items = []
    for value in values:
        if value.strip() and value not in items:
            items.append(value)

    if len(items) > DESCRIPTION_FILTER_MAX_ITEMS:
        raise ValueError(
            f'{key}: at most {DESCRIPTION_FILTER_MAX_ITEMS} '
            'items are allowed'
        )
    if any(
        len(value) > DESCRIPTION_FILTER_MAX_LENGTH
        or DESCRIPTION_FILTER_DELIMITER in value
        for value in items
    ):
        raise ValueError(f'{key}: an item is invalid or too long')

    joined = DESCRIPTION_FILTER_DELIMITER.join(items)
    if len(joined.encode('utf-8')) > DESCRIPTION_FILTER_MAX_BYTES:
        raise ValueError(f'{key}: the selection is too long')

    return joined or None


def parse_description_filter(query_params):
    return parse_list_filter(query_params, 'descrips')


def parse_list_filters(query_params):
    return {
        field: parse_list_filter(query_params, field)
        for field in LIST_FILTER_FIELDS
    }


def parse_stock_filters(query_params):
    filters = {}

    for field in STOCK_FILTER_FIELDS:
        operator = str(
            query_params.get(f'{field}_operator', '')
        ).strip().lower()
        raw_value = query_params.get(f'{field}_value', '')
        raw_value_to = query_params.get(f'{field}_value_to', '')

        if not operator:
            if str(raw_value).strip() or str(raw_value_to).strip():
                raise ValueError(f'{field}: operator is required')
            filters[field] = (None, None, None)
            continue

        if operator not in STOCK_FILTER_OPERATORS:
            raise ValueError(f'{field}: unsupported operator')

        try:
            value = int(raw_value)
        except (TypeError, ValueError):
            raise ValueError(f'{field}: a whole-number value is required')

        value_to = None
        if operator == 'between':
            try:
                value_to = int(raw_value_to)
            except (TypeError, ValueError):
                raise ValueError(
                    f'{field}: both range bounds must be whole numbers'
                )
            if value > value_to:
                raise ValueError(f'{field}: range start must not exceed range end')
        elif str(raw_value_to).strip():
            raise ValueError(f'{field}: second value is only valid for between')

        filters[field] = (operator, value, value_to)

    return filters


def get_saleapp_settings(request):
    """Configuración de SaleApp de la compañía indicada (?cia=) o la del usuario"""
    cia = SaleAppSettings.resolve_company(request.query_params.get('cia'), request.user)
    return SaleAppSettings.for_company(cia)


def queue_order_email(order_id, attachments, include_images, to=None, user_email=None,
                      link_url=None):
    """
    Encola el envío de la orden con los adjuntos indicados: una opción de
    SaleAppSettings (pdf, xlsx o both) o una lista de tipos (p.ej. ['pdf', 'xlsx']).
    to: lista de destinatarios; si no se indica se usa el sendto de la orden.
    user_email: correo del usuario en sesión (Responder a, según EmailSettings).
    link_url: enlace público de la orden a incluir en el cuerpo del correo.
    """
    file_types = (
        list(attachments) if isinstance(attachments, (list, tuple))
        else SaleAppSettings.attachment_types_for(attachments)
    )
    extra = {'to': to} if to else {}
    if user_email:
        extra['user_email'] = user_email
    if link_url:
        extra['link_url'] = link_url
    return send_order_email.delay(
        order_id,
        print_images='1' if include_images else '0',
        file_types=file_types,
        **extra,
    )


def public_order_url(request, order):
    """
    URL pública (frontend) de la orden. La base se toma de FRONTEND_PUBLIC_URL
    o, si no está configurada, del Origin de la petición (lo fija el navegador).
    """
    base = getattr(settings, 'FRONTEND_PUBLIC_URL', '') or request.headers.get('Origin', '')
    if not base:
        return None
    return f"{base.rstrip('/')}/portal/shared-order/{order.public_token}"


class CategoryBrandListAPIView(APIView):
    """ This view returns the list of Departments (DEPTO), Categories (CAT), or Subcategories (SUBCAT)
        along with the brands associated with each of them.
        Parameters: type, cia, dep, cat
        type - List type (DEPTO, CAT, SUBCAT)
        cia - Company
        dep - Department
        cat - Category
        The list returned depends on the value of the parameter passed to the query (p01).
        For example, if p01 = 'DEPTO', the list of departments with the brands associated with each of them will be returned.
        If type = 'DEPTO', the list of departments with the brands associated with each of them will be returned.
        If type = 'CAT', the list of categories with the brands associated with each of them will be returned.
        If type = 'SUBCAT', the list of subcategories with the brands associated with each of them will be returned.
        If type = 'X', an error message will be returned.
    """
    # Vista 35
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, format=None):
        idVista = 35
        # type - List type (DEPTO, CAT, SUBCAT)
        # cia - Company

        type = str(request.query_params.get('type', 'X'))
        dep = str(request.query_params.get('dep', 'ALL'))
        cat = str(request.query_params.get('cat', 'ALL'))
        cia = str(request.query_params.get('cia', '01'))

        if type == 'X':
            return Response([{"RESULT": "NO DATA"}], status=status.HTTP_200_OK)
        if type not in ['DEPTO', 'CAT', 'SCAT', 'BRAND', 'CLI']:
            return Response([{"RESULT": "NO DATA"}], status=status.HTTP_200_OK)

        params = [type, dep, cat, cia]

        qrys = SQLQuery.objects.filter(vista=idVista)

        result = []
        # qrycalling = 'DMC.LINAEE_CATSBRANDS'
        qrycalling = qrys[0].content

        with connections['extdb1'].cursor() as cursor:

            refCursor = cursor.connection.cursor()

            cursor.callproc(qrycalling, params + [refCursor])

            descrip = refCursor.description

            rows = refCursor.fetchall()

            result = [dict(zip([column[0] for column in descrip], row)) for row in rows]

        return Response(result, status=status.HTTP_200_OK)


class ProductsAPIView(APIView):
    """ Returns the list of products according to the filters passed as parameters.
        Parameters: depto, cat, scat, brands, cia, descrips, descrip_text, sku_prefix,
        size, sizes, color, colors, acabado, acabados, stock filters, page, page_size
        size / color / acabado - Text the value must contain
        sizes / colors / acabados - JSON list of exact values
        depto - Department
        cat - Category
        scat - Subcategory
        brands - Brands
        cia - Company
        page - Page number (default: 1)
        page_size - Items per page (default: 20, max: 1000)
        
        Returns paginated results from external stored procedure.
        If no parameters are passed, an error message will be returned.
    """
    # Vista 36
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, format=None):
        idVista = 36
        # depto - DEPARTMENT filter
        # cat - CATEGORY filter
        # scat - SUBCATEGORY filter
        # brands - BRAND filter EJ.: '200,101,151,25'
        # cia - COMPANY filter

        p01 = str(request.query_params.get('depto', '0')).lower().strip()
        p02 = str(request.query_params.get('cat', '0')).lower().strip()
        p03 = str(request.query_params.get('scat', '0')).lower().strip()
        p04_raw = str(request.query_params.get('brands', '')).strip()
        p05 = str(request.query_params.get('cia', '01')).lower().strip()

        # Transform p04 to be compatible with the procedure
        if p04_raw:
            p04_list = p04_raw.split(",")  # Split by commas
            # Add single quotes to each element and join them with commas. EJ.: '200','101','151','25'
            p04 = ",".join([f"'{brand.strip()}'" for brand in p04_list])
        else:
            p04 = ""  # If there are no brands, leave the parameter empty

        try:
            stock_filters = parse_stock_filters(request.query_params)
            text_filters = parse_text_filters(request.query_params)
            descriptions_filter = parse_description_filter(
                request.query_params
            )
            description_text = parse_description_text(request.query_params)
            sku_prefix = parse_sku_prefix(request.query_params)
            list_filters = parse_list_filters(request.query_params)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        pvals = p01 + p02 + p03 + p04 + p05
        has_extra_filters = (
            any(operator for operator, _, _ in stock_filters.values())
            or any(text_filters.values())
            or descriptions_filter is not None
            or description_text is not None
            or sku_prefix is not None
            or any(list_filters.values())
        )

        if pvals == '00001' and not has_extra_filters:
            return Response([{"RESULT": "NO DATA"}], status=status.HTTP_200_OK)

        params = [p01, p02, p03, p04, p05]
        for field in STOCK_FILTER_FIELDS:
            params.extend(stock_filters[field])
        # Positional: must follow LINAEE_SHOPPINGCARTPRODUCTS's signature.
        params.extend([
            text_filters['color'],
            text_filters['acabado'],
            descriptions_filter,
            description_text,
            sku_prefix,
            text_filters['size'],
            list_filters['sizes'],
            list_filters['colors'],
            list_filters['acabados'],
        ])

        qrys = SQLQuery.objects.filter(vista=idVista)

        result = []
        # qrycalling = 'DMC.LINAEE_SHOPPINGCARTPRODUCTS'
        qrycalling = qrys[0].content

        with connections['extdb1'].cursor() as cursor:

            refCursor = cursor.connection.cursor()

            cursor.callproc(qrycalling, params + [refCursor])

            descrip = refCursor.description

            rows = refCursor.fetchall()

            result = [dict(zip([column[0] for column in descrip], row)) for row in rows]

        # Aplicar paginación en memoria
        paginated_result = paginate_stored_procedure_results(
            result, 
            request, 
            page_size=20,  # Tamaño por defecto
            max_page_size=1000  # Máximo permitido
        )

        return Response(paginated_result, status=status.HTTP_200_OK)


class SuggestProductsAPIView(APIView):
    """ Returns up to 20 {name, products} distinct value suggestions.
        Parameters: q, field, depto, cat, scat, brands (comma-separated), cia
        q - Text to look for (min 2 characters)
        field - Column to suggest from: descrip (default), size, color, acabado
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, format=None):
        q = str(request.query_params.get('q', '')).strip()
        field = str(request.query_params.get('field', 'descrip')).strip().lower()
        if field not in SUGGEST_FIELDS:
            return Response(
                {'detail': 'field: unsupported value'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(q) < SUGGEST_MIN_LENGTH:
            return Response([], status=status.HTTP_200_OK)
        if len(q) > TEXT_FILTER_MAX_LENGTH:
            return Response(
                {'detail': f'q: must have at most {TEXT_FILTER_MAX_LENGTH} characters'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        p01 = str(request.query_params.get('depto', '0')).lower().strip()
        p02 = str(request.query_params.get('cat', '0')).lower().strip()
        p03 = str(request.query_params.get('scat', '0')).lower().strip()
        p04 = str(request.query_params.get('brands', '')).replace(' ', '')
        p05 = str(request.query_params.get('cia', '01')).lower().strip()

        if p04 and not BRANDS_LIST_PATTERN.fullmatch(p04):
            return Response(
                {'detail': 'brands: invalid list'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        qrys = SQLQuery.objects.filter(vista=SUGGEST_VISTA)
        if not qrys:
            return Response(
                {'detail': 'Suggestion query is not configured'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        params = [p01, p02, p03, p04 or None, p05, q, field]

        with connections['extdb1'].cursor() as cursor:
            refCursor = cursor.connection.cursor()

            cursor.callproc(qrys[0].content, params + [refCursor])

            descrip = refCursor.description
            rows = refCursor.fetchall()

            result = [dict(zip([column[0] for column in descrip], row)) for row in rows]

        return Response(result, status=status.HTTP_200_OK)


class ItemImagesAPIView(APIView):
    """
    View to list all non-hidden files in a given subfolder.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, subfolder, format=None):
        # Define the path to the images folder
        images_path = os.path.join(settings.MEDIA_ROOT, 'fotos', subfolder)

        if not os.path.exists(images_path):
            return Response({"error": "Subfolder does not exist"}, status=status.HTTP_404_NOT_FOUND)

        # List all non-hidden files in the subfolder
        images = [
            f for f in os.listdir(images_path)
            if os.path.isfile(os.path.join(images_path, f)) and not f.startswith('.')
        ]

        # Create URLs for the images
        image_urls = [
            request.build_absolute_uri(os.path.join(settings.MEDIA_URL, 'fotos', subfolder, image))
            for image in images
        ]

        return Response(image_urls, status=status.HTTP_200_OK)


class ExtOrderMasterViewSet(viewsets.ModelViewSet):
    """
    A simple ViewSet for viewing and editing ExtOrderMaster.
    Including the items associated with each order.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    queryset = ExtOrderMaster.objects.all()
    serializer_class = ExtOrderMasterSerializer

    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['id', 'created_at', 'status', 'created_by__username', 'customer_name']
    ordering_fields = ['id', 'created_at', 'status', 'created_by__username', 'customer_name']

    ordering = ['-created_at']

    # Acción de correo según SaleAppSettings.email_policy: sent | ask | none
    EMAIL_ACTIONS = {
        SaleAppSettings.EmailPolicy.AUTO: 'sent',
        SaleAppSettings.EmailPolicy.ASK: 'ask',
        SaleAppSettings.EmailPolicy.NEVER: 'none',
    }

    def handle_order_email(self, order):
        conf = get_saleapp_settings(self.request)
        action = self.EMAIL_ACTIONS.get(conf.email_policy, 'none')

        if action == 'sent':
            queue_order_email(
                order.id, conf.email_attachments, conf.email_include_images,
                user_email=self.request.user.email,
            )

        # Informa al frontend qué se hizo (o si debe preguntar)
        self.email_info = {
            'action': action,
            'attachments': conf.email_attachments,
            'include_images': conf.email_include_images,
        }

    def perform_create(self, serializer):
        order = serializer.save(created_by=self.request.user, modified_by=self.request.user)
        self.handle_order_email(order)

    def perform_update(self, serializer):
        order = serializer.save(modified_by=self.request.user)
        self.handle_order_email(order)

    def create(self, request, *args, **kwargs):
        response = super().create(request, *args, **kwargs)
        response.data['email'] = self.email_info
        return response

    def update(self, request, *args, **kwargs):
        response = super().update(request, *args, **kwargs)
        response.data['email'] = self.email_info
        return response

    @action(detail=True, methods=['post', 'delete'], url_path='public-link')
    def public_link(self, request, pk=None):
        """
        POST: crea el enlace público o renueva su vigencia.
        DELETE: revoca el enlace (un POST posterior genera un token nuevo).
        """
        order = self.get_object()

        if request.method == 'DELETE':
            order.revoke_public_link()
        else:
            if order.status == 'cancelled':
                return Response(
                    {'error': 'Cancelled orders cannot be shared.', 'code': 'cancelled'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            order.issue_public_link()

        return Response({
            'public_token': order.public_token,
            'public_token_expires_at': order.public_token_expires_at,
        })


class ExtOrderMasterOnlyViewSet(CommonViewSet):
    """
    A simple ViewSet for viewing and editing ExtOrderMaster.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    queryset = ExtOrderMaster.objects.all()
    serializer_class = ExtOrderMasterOnlySerializer


class ExtOrderItemViewSet(CommonViewSet):
    """
    A simple ViewSet for viewing and editing ExtOrderItem.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    queryset = ExtOrderItem.objects.all()
    serializer_class = ExtOrderItemSerializer

class GenerateOrderPDF(APIView):
    """
    Generate a PDF for an order.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, order_id, format=None):
        print_images = str(request.query_params.get('print_images', '')).lower().strip()

        try:
            # Obtener la orden y sus ítems
            order = ExtOrderMaster.objects.get(id=order_id)

            # Renderizar el PDF
            pdf_file = render_order_pdf(order, print_images)

            # Crear la respuesta HTTP con el PDF
            response = HttpResponse(pdf_file.getvalue(), content_type='application/pdf')
            response['Content-Disposition'] = f'attachment; filename="Order_{order.id}.pdf"'
            return response

        except ExtOrderMaster.DoesNotExist:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)


class GenerateOrderCSV(APIView):
    """
    Generate a csv for an order.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, order_id):
        try:
            order = ExtOrderMaster.objects.get(id=order_id)

            conf = get_saleapp_settings(request)
            csv_file = render_order_csv(order, encoding=conf.csv_encoding)

            response = HttpResponse(
                csv_file.getvalue(), content_type=f'text/csv; charset={conf.csv_charset}'
            )
            response['Content-Disposition'] = f'attachment; filename="Orden_{order.id}.csv"'
            return response

        except ExtOrderMaster.DoesNotExist:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)


class GenerateOrderXLSX(APIView):
    """
    Generate an Excel file for an order (with images by default).
    Use ?print_images=0 to omit images.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, order_id):
        print_images = str(request.query_params.get('print_images', '1')).strip().lower() != '0'

        try:
            order = ExtOrderMaster.objects.get(id=order_id)

            xlsx_file = render_order_xlsx(order, print_images)

            response = HttpResponse(
                xlsx_file.getvalue(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            )
            response['Content-Disposition'] = f'attachment; filename="Order_{order.id}.xlsx"'
            return response

        except ExtOrderMaster.DoesNotExist:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)


class PublicOrderBaseView(APIView):
    """
    Base para el enlace público de una orden (sin login).
    - Sin autenticación: un token de sesión vencido en el navegador no debe provocar un 401.
    - Throttle propio por IP.
    - 404 si el token no existe o la orden está inactiva; 410 si el enlace venció
      o la orden fue cancelada.
    """
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'public_order'

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response['Cache-Control'] = 'no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        response['Referrer-Policy'] = 'no-referrer'
        return response

    def get_public_order(self, token):
        """Devuelve (orden, None) o (None, Response de error)."""
        not_found = Response({'error': 'Order not found', 'code': 'not_found'},
                             status=status.HTTP_404_NOT_FOUND)

        order = (
            ExtOrderMaster.objects
            .filter(public_token=token, is_active=True)
            .prefetch_related('items')
            .select_related('created_by')
            .first()
        )
        # La comparación de la BD puede ignorar mayúsculas según la collation
        if order is None or not secrets.compare_digest(order.public_token, token):
            return None, not_found

        if order.status == 'cancelled':
            return None, Response({'error': 'Order cancelled', 'code': 'cancelled'},
                                  status=status.HTTP_410_GONE)

        if order.public_link_expired:
            return None, Response({'error': 'Link expired', 'code': 'expired'},
                                  status=status.HTTP_410_GONE)

        return order, None


class PublicOrderView(PublicOrderBaseView):
    """Orden en solo lectura por su token público."""

    def get(self, request, token):
        order, error = self.get_public_order(token)
        if error:
            return error
        show_logistics = SaleAppSettings.for_order(order).show_item_logistics_public
        serializer = PublicOrderSerializer(order, context={'show_item_logistics': show_logistics})
        return Response(serializer.data)


class PublicOrderPDF(PublicOrderBaseView):
    """PDF público de la orden (sin imágenes y sin datos de contacto del cliente)."""
    throttle_scope = 'public_order_download'

    def get(self, request, token):
        order, error = self.get_public_order(token)
        if error:
            return error

        pdf_file = render_order_pdf(order, print_images='', public=True)
        response = HttpResponse(pdf_file.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="Order_{order.id}.pdf"'
        return response


class PublicOrderXLSX(PublicOrderBaseView):
    """Excel público de la orden (con miniaturas y sin datos de contacto del cliente)."""
    throttle_scope = 'public_order_download'

    def get(self, request, token):
        order, error = self.get_public_order(token)
        if error:
            return error

        xlsx_file = render_order_xlsx(order, print_images=True, public=True)
        response = HttpResponse(
            xlsx_file.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = f'attachment; filename="Order_{order.id}.xlsx"'
        return response


class SendOrderPDFEmail(APIView):
    """
    Endpoint para generar un PDF y enviarlo por correo electrónico.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        # Obtener el parámetro 'print_images' de los query params
        print_images = request.query_params.get('print_images', '').strip().lower()

        # Llamar a la tarea de Celery para enviar el correo con el PDF
        send_order_email.delay(
            order_id, print_images=print_images, file_type='pdf', user_email=request.user.email
        )

        return Response({'message': f'PDF email task initiated for order {order_id}'}, status=status.HTTP_202_ACCEPTED)


class SendOrderCSVEmail(APIView):
    """
    Endpoint para generar un CSV y enviarlo por correo electrónico.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        # Llamar a la tarea de Celery para enviar el correo con el CSV
        send_order_email.delay(
            order_id, file_type='csv', user_email=request.user.email,
            csv_encoding=get_saleapp_settings(request).csv_encoding,
        )

        return Response({'message': f'CSV email task initiated for order {order_id}'}, status=status.HTTP_202_ACCEPTED)


class SendOrderEmail(APIView):
    """
    Envía la orden por correo con los adjuntos indicados.
    Body: attachments (lista de pdf | xlsx, puede ir vacía; o bien pdf | xlsx | both),
    include_images (bool), include_link (bool: incluye el enlace público vigente
    en el cuerpo), sendto (destinatarios separados por coma; si no se indica,
    el de la orden).
    Lo que no se indique se toma de la configuración de SaleApp.
    """
    FILE_TYPES = ('pdf', 'xlsx')

    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        order = ExtOrderMaster.objects.filter(id=order_id).first()
        if order is None:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)

        conf = get_saleapp_settings(request)
        attachments = request.data.get('attachments', conf.email_attachments)
        include_images = request.data.get('include_images', conf.email_include_images)
        include_link = bool(request.data.get('include_link', False))

        if isinstance(attachments, list):
            if any(a not in self.FILE_TYPES for a in attachments):
                return Response(
                    {'attachments': [f"Use any of: {', '.join(self.FILE_TYPES)}"]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            attachments = list(dict.fromkeys(attachments))
        elif attachments not in SaleAppSettings.EmailAttachments.values:
            return Response(
                {'attachments': [f"Use one of: {', '.join(SaleAppSettings.EmailAttachments.values)}"]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not attachments and not include_link:
            return Response(
                {'attachments': ['Select at least one attachment or the public link']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        link_url = None
        if include_link:
            if (order.status == 'cancelled' or not order.public_token
                    or order.public_link_expired):
                return Response(
                    {'error': 'The order has no active public link.', 'code': 'no_link'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            link_url = public_order_url(request, order)
            if not link_url:
                return Response(
                    {'error': 'Public link URL could not be determined.', 'code': 'no_link_url'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        to = [e.strip() for e in re.split(r'[,;]', request.data.get('sendto') or '') if e.strip()]
        try:
            for addr in to:
                validate_email(addr)
        except ValidationError:
            return Response(
                {'sendto': [f'Invalid email address: {addr}']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        queue_order_email(
            order_id, attachments, bool(include_images), to=to, user_email=request.user.email,
            link_url=link_url,
        )

        return Response({'message': f'Email task initiated for order {order_id}'}, status=status.HTTP_202_ACCEPTED)


class SaleAppSettingsView(APIView):
    """
    Consulta (usuarios autenticados) y actualiza (acceso a configuración)
    la configuración de SaleApp de la compañía (?cia=).
    """
    authentication_classes = [authentication.TokenAuthentication]

    def get_permissions(self):
        if self.request.method == 'GET':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), HasConfigAccess()]

    def get(self, request):
        conf = get_saleapp_settings(request)
        return Response(SaleAppSettingsSerializer(conf).data)

    def put(self, request):
        conf = get_saleapp_settings(request)
        serializer = SaleAppSettingsSerializer(conf, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        if not conf.created_by:
            conf.created_by = request.user
        serializer.save(modified_by=request.user)
        return Response(serializer.data)


class TaskStatus(APIView):
    """
    Return the status of a task.
    """
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, taskid, format=None):
        """
        Get the status of a task.
        :param request: The request object.
        :param taskid: The ID of the task.
        :param format: The format of the response.
        :return: A JSON response with the status of the task.
        """

        if taskid:
            task = AsyncResult(taskid)
            state = task.state

            if state == 'FAILURE':
                error = str(task.result)
                response = {
                    'state': state,
                    'result': None,
                    'error': error,
                }
            else:
                response = {
                    'state': state,
                    'result': task.result,
                }
            return Response(response, status=status.HTTP_200_OK)


class SendWelcomeEmail(APIView):
    authentication_classes = [authentication.TokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, format=None):
        user = request.user  # Corrected to access the user object directly
        print('***** USER *****', user)
        task = task_send_welcome_email.apply_async(args=[user.pk], countdown=10)
        # Get the task ID
        task_id = task.id

        # Return a response to the client
        return Response({'message': 'Task started successfully', 'task_id': task_id})
