from rest_framework import serializers
from .models import Product, Sale, SaleItem


class ProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ['id', 'name', 'price', 'stock', 'created_at']


class SaleItemInputSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    qty = serializers.IntegerField(min_value=1)


class CreateSaleSerializer(serializers.Serializer):
    cashier_id = serializers.UUIDField()
    items = SaleItemInputSerializer(many=True, allow_empty=False)