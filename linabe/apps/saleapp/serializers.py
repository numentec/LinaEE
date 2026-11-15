from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from .models import ExtOrderMaster, ExtOrderItem, SaleAppSettings

REVERT_TO_PENDING_PERM = 'saleapp.revert_order_to_pending'


def check_revert_to_pending(serializer, attrs):
    """Devolver una orden a 'pending' requiere permiso (o ser superuser)."""
    instance = serializer.instance
    if instance and attrs.get('status') == 'pending' and instance.status != 'pending':
        request = serializer.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.has_perm(REVERT_TO_PENDING_PERM):
            raise PermissionDenied('You are not allowed to revert an order to Pending.')


class ExtOrderItemSerializer(serializers.ModelSerializer):

    # Campo personalizado que no está en el modelo
    image = serializers.SerializerMethodField()

    class Meta:
        model = ExtOrderItem
        fields = ['id', 'sku', 'name', 'quantity', 'price', 'discount_percentage', 'discount', 'tax', 'total',
                  'package', 'volume', 'weight', 'image']
        read_only_fields = ('id',)

    def get_image(self, obj):
        # Devuelve el valor del campo sku concatenado con ".JPG"
        return f"{obj.sku}.jpg"


class ExtOrderMasterSerializer(serializers.ModelSerializer):
    """Serializer para el modelo ExtOrderMaster con items anidados."""
    items = ExtOrderItemSerializer(many=True)

    created_by = serializers.StringRelatedField(default=serializers.CurrentUserDefault(), read_only=True)
    modified_by = serializers.StringRelatedField(default=serializers.CurrentUserDefault(), read_only=True)

    class Meta:
        model = ExtOrderMaster
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'created_by', 'modified_by',
                            'public_token', 'public_token_expires_at')

    def create(self, validated_data):
        items_data = validated_data.pop('items')
        order = ExtOrderMaster.objects.create(**validated_data)

        for item_data in items_data:
            ExtOrderItem.objects.create(extorder=order, **item_data)

        return order

    def validate(self, attrs):
        # Una orden cancelada no se puede modificar
        if self.instance and self.instance.status == 'cancelled':
            raise serializers.ValidationError('Cancelled orders cannot be modified.')
        # Los items solo se pueden modificar mientras la orden esté pendiente
        if self.instance and 'items' in attrs and self.instance.status != 'pending':
            raise serializers.ValidationError('Only pending orders can be modified.')
        check_revert_to_pending(self, attrs)
        return attrs

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)

        # Update master data
        instance.name = validated_data.get('name', instance.name)
        instance.delivery_to = validated_data.get('delivery_to', instance.delivery_to)
        instance.carrier_tag = validated_data.get('carrier_tag', instance.carrier_tag)
        instance.ciaext = validated_data.get('ciaext', instance.ciaext)
        instance.customer_id = validated_data.get('customer_id', instance.customer_id)
        instance.customer_name = validated_data.get('customer_name', instance.customer_name)
        instance.customer_email = validated_data.get('customer_email', instance.customer_email)
        instance.customer_cel = validated_data.get('customer_cel', instance.customer_cel)
        instance.sendto = validated_data.get('sendto', instance.sendto)
        instance.sendcc = validated_data.get('sendcc', instance.sendcc)
        instance.subject = validated_data.get('subject', instance.subject)
        instance.saleref = validated_data.get('saleref', instance.saleref)
        instance.link = validated_data.get('link', instance.link)
        instance.perm = validated_data.get('perm', instance.perm)
        instance.source = validated_data.get('source', instance.source)
        instance.discount_percentage = validated_data.get('discount_percentage', instance.discount_percentage)
        instance.subtotal = validated_data.get('subtotal', instance.subtotal)
        instance.discount = validated_data.get('discount', instance.discount)
        instance.tax = validated_data.get('tax', instance.tax)
        instance.total = validated_data.get('total', instance.total)
        instance.status = validated_data.get('status', instance.status)
        instance.save()

        # Clear existing items and create new ones
        if items_data is not None:
            instance.items.all().delete()
            for item_data in items_data:
                ExtOrderItem.objects.create(extorder=instance, **item_data)

        return instance


class ExtOrderMasterOnlySerializer(serializers.ModelSerializer):

    class Meta:
        model = ExtOrderMaster
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'created_by',
                            'public_token', 'public_token_expires_at')

    def validate(self, attrs):
        # Una orden cancelada no se puede modificar
        if self.instance and self.instance.status == 'cancelled':
            raise serializers.ValidationError('Cancelled orders cannot be modified.')
        check_revert_to_pending(self, attrs)
        return attrs


LOGISTICS_FIELDS = ('package', 'volume', 'weight')


class PublicOrderItemSerializer(serializers.ModelSerializer):
    """Items de una orden para el enlace público (lista explícita de campos)."""
    image = serializers.SerializerMethodField()

    class Meta:
        model = ExtOrderItem
        fields = ['id', 'sku', 'name', 'quantity', 'price', 'package', 'volume', 'weight', 'image']
        read_only_fields = fields

    def get_image(self, obj):
        return f"{obj.sku}.jpg"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Los datos logísticos solo se exponen si la configuración lo permite
        if not self.context.get('show_item_logistics'):
            for field in LOGISTICS_FIELDS:
                data.pop(field, None)
        return data


class PublicOrderSerializer(serializers.ModelSerializer):
    """
    Orden para el enlace público (sin login).
    No expone datos de contacto del cliente ni campos internos.
    """
    items = PublicOrderItemSerializer(many=True, read_only=True)
    seller = serializers.SerializerMethodField()
    show_item_logistics = serializers.SerializerMethodField()

    class Meta:
        model = ExtOrderMaster
        fields = ['id', 'name', 'customer_name', 'delivery_to', 'carrier_tag', 'status',
                  'total', 'created_at', 'modified_at', 'public_token_expires_at', 'items',
                  'seller', 'show_item_logistics']
        read_only_fields = fields

    def get_show_item_logistics(self, obj):
        """True si los items incluyen package, volume y weight (context de la vista)."""
        return bool(self.context.get('show_item_logistics'))

    def get_seller(self, obj):
        """Contacto del vendedor (nombre, email y teléfono), o None si no hay."""
        user = obj.created_by
        if user is None:
            return None
        return {
            'name': user.get_full_name() or user.username,
            'email': user.email or '',
            'phone': getattr(user, 'tel1', '') or '',
        }


class SaleAppSettingsSerializer(serializers.ModelSerializer):
    """Configuración de SaleApp por compañía."""

    company_name = serializers.CharField(source='company.nombre', read_only=True)

    class Meta:
        model = SaleAppSettings
        fields = (
            'company', 'company_name',
            'email_policy', 'email_attachments', 'email_include_images',
            'show_package_info', 'show_item_logistics_orders', 'show_item_logistics_public',
            'csv_encoding',
            'modified_at',
        )
        read_only_fields = ('company', 'modified_at')
