import io
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from PIL import Image, ImageDraw

from core.models import Account, MenuItem, Order, OrderItem, OrderStatusEvent, RentRule
from core.services import pay_order, top_up

MENU_DATA = [
    # (name, category, price, bg_color)
    ("Chicken Biryani", "Meals", "180", "#e11d48"),
    ("Beef Tehari", "Meals", "170", "#b91c1c"),
    ("Khichuri", "Meals", "120", "#d97706"),
    ("Egg Fried Rice", "Meals", "110", "#ca8a04"),
    ("Chicken Burger", "Snacks", "140", "#ea580c"),
    ("Singara (2 pcs)", "Snacks", "30", "#65a30d"),
    ("Samosa (2 pcs)", "Snacks", "30", "#16a34a"),
    ("Tea", "Drinks", "20", "#0284c7"),
    ("Coffee", "Drinks", "50", "#7c3aed"),
    ("Mineral Water", "Drinks", "20", "#0891b2"),
]

USERS = [
    ("student1", "CARD0001", "1111", Account.STUDENT, "Amina Rahman", "STU-2026-001", "1000.00"),
    ("student2", "CARD0002", "2222", Account.STUDENT, "Tanvir Hasan", "STU-2026-002", "1000.00"),
    ("student3", "CARD0003", "3333", Account.STUDENT, "Nusrat Jahan", "STU-2026-003", "1000.00"),
    ("teacher1", "CARD0004", "4444", Account.TEACHER, "Dr. Tariq Mahmud", "FAC-101", "1500.00"),
    ("teacher2", "CARD0005", "5555", Account.TEACHER, "Prof. Farhana Kabir", "FAC-102", "1500.00"),
    ("unistaff1", "CARD0006", "6666", Account.UNIVERSITY_STAFF, "Kamrul Islam", "STF-001", "800.00"),
]


def generate_placeholder_image(name, color_hex):
    """Generate a clean 400x300 placeholder image with Pillow (no scraped images)."""
    img = Image.new("RGB", (400, 300), color=color_hex)
    draw = ImageDraw.Draw(img)
    # Draw simple decorative banner
    draw.rectangle([20, 20, 380, 280], outline="#ffffff", width=4)
    # Save to buffer
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return ContentFile(buf.getvalue(), name=f"{name.lower().replace(' ', '_')}.jpg")


def generate_thumbnail(content_file):
    img = Image.open(content_file)
    img.thumbnail((200, 200), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return ContentFile(buf.getvalue(), name=f"thumb_{content_file.name}")


class Command(BaseCommand):
    help = "Idempotently create demo accounts, staff/admin accounts, menu with images, and demo orders."

    def handle(self, *args, **options):
        User = get_user_model()

        # 1. Admin user
        admin_user, created = User.objects.get_or_create(username="admin")
        if created or not admin_user.is_superuser:
            admin_user.set_password("admin1234")
            admin_user.is_superuser = True
            admin_user.is_staff = True
            admin_user.save()

        # 2. Groups & Staff / University Admin users
        catering_group, _ = Group.objects.get_or_create(name="Catering")
        uni_group, _ = Group.objects.get_or_create(name="University Admin")

        kitchen_user, created = User.objects.get_or_create(username="kitchen")
        if created or not kitchen_user.is_staff:
            kitchen_user.set_password("kitchen1234")
            kitchen_user.is_staff = True
            kitchen_user.save()
        kitchen_user.groups.add(catering_group)

        uni_user, created = User.objects.get_or_create(username="uni")
        if created:
            uni_user.set_password("uni1234")
            uni_user.is_staff = True
            uni_user.save()
        uni_user.groups.add(uni_group)

        # 3. Card accounts (students, teachers, university staff)
        primary_acct = None
        for username, uid, pin, acct_type, full_name, univ_id, initial_amt in USERS:
            user, _ = User.objects.get_or_create(username=username)
            acct, acct_created = Account.objects.get_or_create(
                card_uid=uid,
                defaults={
                    "user": user,
                    "active": True,
                    "account_type": acct_type,
                    "full_name": full_name,
                    "university_id": univ_id,
                },
            )
            acct.user = user
            acct.account_type = acct_type
            acct.full_name = full_name
            acct.university_id = univ_id
            acct.set_pin(pin)
            acct.save()
            top_up(acct, initial_amt, f"seed-topup-{uid}", reference="Initial Seed")
            if uid == "CARD0001":
                primary_acct = acct

        # 4. Menu items with generated placeholder images & thumbnails
        created_items = []
        for name, category, price, color in MENU_DATA:
            item, it_created = MenuItem.objects.get_or_create(
                name=name,
                defaults={
                    "category": category,
                    "price": Decimal(price),
                    "available": True,
                    "archived": False,
                },
            )
            if not item.image:
                img_file = generate_placeholder_image(name, color)
                item.image.save(img_file.name, img_file, save=False)
                thumb_file = generate_thumbnail(img_file)
                item.thumbnail.save(thumb_file.name, thumb_file, save=False)
                item.save()
            created_items.append(item)

        # 5. Synthetic demo orders (labelled DEMO in note, never real evidence)
        if primary_acct and not Order.objects.filter(note__startswith="DEMO").exists():
            # Demo Order 1: Received (in kitchen queue)
            o1 = Order.objects.create(
                account=primary_acct,
                total=Decimal("0.00"),
                status=Order.PENDING_PAYMENT,
                note="DEMO: Sample active order",
            )
            OrderItem.objects.create(order=o1, menu_item=created_items[0], quantity=1, unit_price=created_items[0].price)
            OrderItem.objects.create(order=o1, menu_item=created_items[7], quantity=2, unit_price=created_items[7].price)
            pay_order(o1.pk, "1111", "demo-payment-key-1")

            # Demo Order 2: Preparing
            o2 = Order.objects.create(
                account=primary_acct,
                total=Decimal("0.00"),
                status=Order.PENDING_PAYMENT,
                note="DEMO: Sample preparing order",
            )
            OrderItem.objects.create(order=o2, menu_item=created_items[4], quantity=1, unit_price=created_items[4].price)
            pay_order(o2.pk, "1111", "demo-payment-key-2")
            o2.status = Order.PREPARING
            o2.save(update_fields=["status"])
            OrderStatusEvent.objects.create(order=o2, status=Order.PREPARING, changed_by=kitchen_user)

            # Demo Order 3: Ready
            o3 = Order.objects.create(
                account=primary_acct,
                total=Decimal("0.00"),
                status=Order.PENDING_PAYMENT,
                note="DEMO: Sample ready order",
            )
            OrderItem.objects.create(order=o3, menu_item=created_items[1], quantity=1, unit_price=created_items[1].price)
            pay_order(o3.pk, "1111", "demo-payment-key-3")
            o3.status = Order.READY
            o3.save(update_fields=["status"])
            OrderStatusEvent.objects.create(order=o3, status=Order.PREPARING, changed_by=kitchen_user)
            OrderStatusEvent.objects.create(order=o3, status=Order.READY, changed_by=kitchen_user)

        # 6. Default Rent Rule
        from datetime import date
        RentRule.objects.get_or_create(
            effective_from=date(2026, 1, 1),
            defaults={
                "floor_bdt_per_day": Decimal("500.00"),
                "percent": Decimal("10.00"),
            },
        )

        self.stdout.write(
            self.style.SUCCESS(
                "Demo data ready.\n"
                "  - Admin: admin / admin1234\n"
                "  - Kitchen: kitchen / kitchen1234\n"
                "  - Student: CARD0001 / PIN 1111 (Balance: ৳1000)\n"
                "  - Demo orders labelled DEMO created."
            )
        )
