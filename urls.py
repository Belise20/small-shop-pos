from django.urls import path
from . import views

urlpatterns = [
    path('products/', views.product_list_create, name='product-list-create'),
    path('products/<int:pk>/', views.product_detail, name='product-detail'),
    path('sales/', views.sale_list_create, name='sale-list-create'),
    path('analytics/', views.analytics_view, name='analytics'),
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('staff/', views.staff_list_view, name='staff-list'),
    path('staff/<int:user_id>/approve/', views.approve_staff_view, name='approve-staff'),
]