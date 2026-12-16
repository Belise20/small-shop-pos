from decimal import Decimal
from django.contrib.auth import authenticate
from django.contrib.auth.models import Group, User
from django.db import connection, transaction
from django.db.models import F, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response


# ---------------------------------------------------------------------------
# Role & Auth Helpers ('cashier' and 'owner')
# ---------------------------------------------------------------------------

def _resolve_shop_role(user):
    if (
        user.is_superuser
        or user.is_staff
        or user.groups.filter(name__iexact='owner').exists()
    ):
        return 'owner'
    return 'cashier'


def _get_acting_user(request):
    username = (
        request.headers.get('X-Username')
        or request.data.get('username')
        or request.query_params.get('username')
        or ''
    ).strip()
    if not username:
        return None
    return User.objects.filter(username__iexact=username, is_active=True).first()


# ---------------------------------------------------------------------------
# Authentication & Account Approval Endpoints
# ---------------------------------------------------------------------------

@api_view(['POST'])
def register_view(request):
    username = (request.data.get('username') or '').strip()
    email = (request.data.get('email') or '').strip()
    password = request.data.get('password') or ''
    requested_role = (request.data.get('role') or 'cashier').strip().lower()

    if not username or not password:
        return Response(
            {'error': 'Username and password are required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if len(password) < 6:
        return Response(
            {'error': 'Password must be at least 6 characters.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if requested_role not in ('cashier', 'owner'):
        return Response(
            {'error': "Role must be 'cashier' or 'owner'."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if User.objects.filter(username__iexact=username).exists():
        return Response(
            {'error': 'Username is already taken.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    make_owner = requested_role == 'owner'
    with transaction.atomic():
        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            is_active=False,
            is_staff=make_owner,
            is_superuser=False,
        )
        group_name = 'owner' if make_owner else 'cashier'
        role_group, _ = Group.objects.get_or_create(name=group_name)
        user.groups.add(role_group)

    return Response(
        {
            'message': "Account created as 'cashier'. Waiting for 'owner' approval before login.",
            'user_id': user.id,
            'username': user.username,
            'role': 'cashier' if not make_owner else 'owner',
            'is_active': user.is_active,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['POST'])
def login_view(request):
    username = (request.data.get('username') or '').strip()
    password = request.data.get('password') or ''

    if not username or not password:
        return Response(
            {'error': 'Username and password are required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    pending_user = User.objects.filter(username__iexact=username).first()
    if pending_user and pending_user.check_password(password) and not pending_user.is_active:
        return Response(
            {'error': "Your account is pending 'owner' approval."},
            status=status.HTTP_403_FORBIDDEN,
        )

    user = authenticate(username=username, password=password)
    if user is None:
        return Response(
            {'error': 'Invalid username or password.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    role = _resolve_shop_role(user)

    return Response(
        {
            'message': 'Login successful',
            'user_id': user.id,
            'username': user.username,
            'role': role,
            'redirect_to': '/owner-dashboard/' if role == 'owner' else '/pos/',
        },
        status=status.HTTP_200_OK,
    )


@api_view(['GET'])
def staff_list_view(request):
    actor = _get_acting_user(request)
    if not actor:
        return Response(
            {'error': 'Authentication required.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if _resolve_shop_role(actor) != 'owner':
        return Response(
            {'error': "Only an 'owner' can view or manage accounts."},
            status=status.HTTP_403_FORBIDDEN,
        )

    users = User.objects.exclude(id=actor.id).order_by('-date_joined')
    data = [
        {
            'id': u.id,
            'username': u.username,
            'email': u.email,
            'role': _resolve_shop_role(u),
            'is_active': u.is_active,
            'status': 'Approved' if u.is_active else 'Pending Approval',
        }
        for u in users
    ]
    return Response({'users': data}, status=status.HTTP_200_OK)


@api_view(['POST'])
def approve_staff_view(request, user_id):
    actor = _get_acting_user(request)
    if not actor:
        return Response(
            {'error': 'Authentication required.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if _resolve_shop_role(actor) != 'owner':
        return Response(
            {'error': "Only an 'owner' can approve accounts."},
            status=status.HTTP_403_FORBIDDEN,
        )

    target = User.objects.filter(id=user_id).first()
    if not target:
        return Response(
            {'error': 'User account not found.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    assigned_role = (request.data.get('role') or _resolve_shop_role(target)).strip().lower()
    if assigned_role not in ('cashier', 'owner'):
        return Response(
            {'error': "Role must be 'cashier' or 'owner'."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    with transaction.atomic():
        target.is_active = True
        target.is_staff = assigned_role == 'owner'
        target.save(update_fields=['is_active', 'is_staff'])

        cashier_grp, _ = Group.objects.get_or_create(name='cashier')
        owner_grp, _ = Group.objects.get_or_create(name='owner')
        target.groups.remove(cashier_grp, owner_grp)
        target.groups.add(owner_grp if assigned_role == 'owner' else cashier_grp)

    return Response(
        {
            'message': f"Account '{target.username}' approved as '{assigned_role}'.",
            'user_id': target.id,
            'username': target.username,
            'role': assigned_role,
            'is_active': target.is_active,
        },
        status=status.HTTP_200_OK,
    )


# ---------------------------------------------------------------------------
# Products, Sales & Analytics Endpoints (Project 33)
# ---------------------------------------------------------------------------

def _fetch_products_rows():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, name, price, stock FROM products ORDER BY id ASC"
        )
        cols = [c[0] for c in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]


@api_view(['GET', 'POST'])
def product_list_create(request):
    if request.method == 'GET':
        try:
            products = _fetch_products_rows()
            return Response(products, status=status.HTTP_200_OK)
        except Exception as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    actor = _get_acting_user(request)
    if actor and _resolve_shop_role(actor) != 'owner':
        return Response(
            {'error': "Only an 'owner' can create products."},
            status=status.HTTP_403_FORBIDDEN,
        )

    name = (request.data.get('name') or '').strip()
    price = request.data.get('price')
    stock = request.data.get('stock')

    if not name:
        return Response({'error': 'Product name is required.'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        price_val = Decimal(str(price))
        stock_val = int(stock)
    except (TypeError, ValueError, ArithmeticError):
        return Response({'error': 'Valid numeric price and integer stock are required.'}, status=status.HTTP_400_BAD_REQUEST)

    if price_val < 0 or stock_val < 0:
        return Response({'error': 'Price and stock cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)

    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO products (name, price, stock) VALUES (%s, %s, %s) RETURNING id, name, price, stock",
            [name, price_val, stock_val],
        )
        row = cursor.fetchone()

    return Response(
        {'id': row[0], 'name': row[1], 'price': row[2], 'stock': row[3]},
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET', 'PATCH', 'DELETE'])
def product_detail(request, pk):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, name, price, stock FROM products WHERE id = %s",
            [pk],
        )
        existing = cursor.fetchone()

    if not existing:
        return Response({'error': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)

    if request.method == 'GET':
        return Response(
            {'id': existing[0], 'name': existing[1], 'price': existing[2], 'stock': existing[3]},
            status=status.HTTP_200_OK,
        )

    actor = _get_acting_user(request)
    if actor and _resolve_shop_role(actor) != 'owner':
        return Response(
            {'error': "Only an 'owner' can modify or delete products."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if request.method == 'DELETE':
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM products WHERE id = %s", [pk])
        return Response({'message': 'Product deleted.'}, status=status.HTTP_200_OK)

    # PATCH
    name = existing[1] if 'name' not in request.data else (request.data.get('name') or '').strip()
    if not name:
        return Response({'error': 'Product name cannot be empty.'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        price_val = Decimal(str(existing[2])) if 'price' not in request.data else Decimal(str(request.data.get('price')))
        stock_val = int(existing[3]) if 'stock' not in request.data else int(request.data.get('stock'))
    except (TypeError, ValueError, ArithmeticError):
        return Response({'error': 'Invalid price or stock value.'}, status=status.HTTP_400_BAD_REQUEST)

    if price_val < 0 or stock_val < 0:
        return Response({'error': 'Price and stock cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)

    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE products SET name = %s, price = %s, stock = %s WHERE id = %s RETURNING id, name, price, stock",
            [name, price_val, stock_val, pk],
        )
        updated = cursor.fetchone()

    return Response(
        {'id': updated[0], 'name': updated[1], 'price': updated[2], 'stock': updated[3]},
        status=status.HTTP_200_OK,
    )


@api_view(['GET', 'POST'])
def sale_list_create(request):
    if request.method == 'GET':
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, total, cashier_id FROM sales ORDER BY id DESC"
            )
            rows = cursor.fetchall()
        sales = [{'id': r[0], 'total': r[1], 'cashier_id': str(r[2]) if r[2] is not None else None} for r in rows]
        return Response(sales, status=status.HTTP_200_OK)

    items = request.data.get('items')
    cashier_id = request.data.get('cashier_id')

    if not isinstance(items, list) or len(items) == 0:
        return Response(
            {'error': 'Request must include a non-empty "items" list.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Any client-supplied price/total is intentionally ignored; server computes from DB prices.
    with transaction.atomic():
        computed_total = Decimal('0.00')
        line_records = []

        with connection.cursor() as cursor:
            for item in items:
                if not isinstance(item, dict):
                    return Response({'error': 'Each cart item must be an object.'}, status=status.HTTP_400_BAD_REQUEST)

                product_id = item.get('product_id')
                qty = item.get('qty')

                try:
                    product_id_int = int(product_id)
                    qty_int = int(qty)
                except (TypeError, ValueError):
                    return Response({'error': 'Each item requires integer product_id and qty.'}, status=status.HTTP_400_BAD_REQUEST)

                if qty_int <= 0:
                    return Response({'error': 'Quantity must be greater than zero.'}, status=status.HTTP_400_BAD_REQUEST)

                cursor.execute(
                    "SELECT id, name, price, stock FROM products WHERE id = %s FOR UPDATE",
                    [product_id_int],
                )
                prod = cursor.fetchone()
                if not prod:
                    return Response(
                        {'error': f'Product {product_id_int} not found.'},
                        status=status.HTTP_404_NOT_FOUND,
                    )

                unit_price = Decimal(str(prod[2]))
                available_stock = int(prod[3])

                if qty_int > available_stock:
                    return Response(
                        {'error': f'Insufficient stock for "{prod[1]}". Available: {available_stock}, requested: {qty_int}.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                new_stock = available_stock - qty_int
                cursor.execute(
                    "UPDATE products SET stock = %s WHERE id = %s",
                    [new_stock, product_id_int],
                )

                subtotal = unit_price * qty_int
                computed_total += subtotal
                line_records.append(
                    {
                        'product_id': product_id_int,
                        'name': prod[1],
                        'unit_price': str(unit_price),
                        'qty': qty_int,
                        'subtotal': str(subtotal),
                    }
                )

            cursor.execute(
                "INSERT INTO sales (total, cashier_id) VALUES (%s, %s) RETURNING id, total, cashier_id",
                [computed_total, cashier_id],
            )
            sale_row = cursor.fetchone()
            sale_id = sale_row[0]

            for rec in line_records:
                cursor.execute(
                    "INSERT INTO sale_items (sale_id, product_id, qty) VALUES (%s, %s, %s)",
                    [sale_id, rec['product_id'], rec['qty']],
                )

    return Response(
        {
            'message': 'Sale completed successfully',
            'sale_id': sale_id,
            'total': str(computed_total),
            'cashier_id': str(sale_row[2]) if sale_row[2] is not None else None,
            'items': line_records,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET'])
def analytics_view(request):
    low_stock_threshold = 5
    try:
        threshold_param = request.query_params.get('threshold')
        if threshold_param is not None:
            low_stock_threshold = max(0, int(threshold_param))
    except ValueError:
        return Response({'error': 'Invalid threshold parameter.'}, status=status.HTTP_400_BAD_REQUEST)

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, name, price, stock FROM products WHERE stock <= %s ORDER BY stock ASC, id ASC",
            [low_stock_threshold],
        )
        low_stock_rows = cursor.fetchall()

        cursor.execute(
            "SELECT COALESCE(SUM(total), 0), COUNT(*) FROM sales"
        )
        summary_row = cursor.fetchone()

    low_stock = [
        {'id': r[0], 'name': r[1], 'price': r[2], 'stock': r[3]}
        for r in low_stock_rows
    ]

    return Response(
        {
            'total_revenue': summary_row[0],
            'total_sales_count': summary_row[1],
            'low_stock_threshold': low_stock_threshold,
            'low_stock_items': low_stock,
        },
        status=status.HTTP_200_OK,
    )