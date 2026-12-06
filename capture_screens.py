import os
import subprocess
import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
SCREENS_DIR = BASE_DIR / "docs" / "screens"
SCREENS_DIR.mkdir(parents=True, exist_ok=True)

def main():
    # 1. Start Django server
    env = os.environ.copy()
    server_proc = subprocess.Popen(
        [sys.executable, "manage.py", "runserver", "127.0.0.1:8000"],
        cwd=str(BASE_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(3)

    try:
        with sync_playwright() as p:
            # Use installed Edge or Chrome channel
            browser = None
            for channel in ["msedge", "chrome"]:
                try:
                    browser = p.chromium.launch(channel=channel, headless=True)
                    print(f"Launched browser with channel: {channel}")
                    break
                except Exception as e:
                    print(f"Channel {channel} failed: {e}")

            if not browser:
                raise RuntimeError("Could not launch Chromium/Edge browser.")

            # Context 1: Kiosk Flow
            context_kiosk = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context_kiosk.new_page()

            # 01-welcome
            page.goto("http://127.0.0.1:8000/")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(SCREENS_DIR / "01-welcome.png"))
            print("Captured 01-welcome.png")

            # 02-menu
            page.goto("http://127.0.0.1:8000/menu/")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(SCREENS_DIR / "02-menu.png"))
            print("Captured 02-menu.png")

            # Add first item to cart and capture menu with order panel
            page.click("button.btn-add-cart")
            page.wait_for_selector(".order-line")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(SCREENS_DIR / "02b-menu-order-panel.png"))
            print("Captured 02b-menu-order-panel.png")

            # 03-cart
            page.goto("http://127.0.0.1:8000/cart/")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(SCREENS_DIR / "03-cart.png"))
            print("Captured 03-cart.png")

            # 04-scan
            page.goto("http://127.0.0.1:8000/pay/")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(SCREENS_DIR / "04-scan.png"))
            print("Captured 04-scan.png")

            # Enter card UID
            page.fill("input[name=card_uid]", "CARD0001")
            page.click("button[type=submit]")
            page.wait_for_load_state("networkidle")

            # 05-pin
            page.screenshot(path=str(SCREENS_DIR / "05-pin.png"))
            print("Captured 05-pin.png")

            # Enter PIN and confirm
            page.fill("input[name=pin]", "1111")
            page.click("button[type=submit]")
            page.wait_for_load_state("networkidle")

            # 06-receipt
            page.screenshot(path=str(SCREENS_DIR / "06-receipt.png"))
            print("Captured 06-receipt.png")

            context_kiosk.close()

            # Context 2: Staff Dashboard
            context_staff = browser.new_context(viewport={"width": 1280, "height": 800})
            staff_page = context_staff.new_page()

            # Login as kitchen staff
            staff_page.goto("http://127.0.0.1:8000/accounts/login/")
            staff_page.fill("input[name=username]", "kitchen")
            staff_page.fill("input[name=password]", "kitchen1234")
            staff_page.click("button[type=submit]")
            staff_page.wait_for_load_state("networkidle")

            # 07-staff-orders
            staff_page.goto("http://127.0.0.1:8000/staff/orders/")
            staff_page.wait_for_load_state("networkidle")
            staff_page.screenshot(path=str(SCREENS_DIR / "07-staff-orders.png"))
            print("Captured 07-staff-orders.png")

            # 08-staff-menu
            staff_page.goto("http://127.0.0.1:8000/staff/menu/")
            staff_page.wait_for_load_state("networkidle")
            staff_page.screenshot(path=str(SCREENS_DIR / "08-staff-menu.png"))
            print("Captured 08-staff-menu.png")

            # 09-staff-item-edit
            staff_page.goto("http://127.0.0.1:8000/staff/menu/1/edit/")
            staff_page.wait_for_load_state("networkidle")
            staff_page.screenshot(path=str(SCREENS_DIR / "09-staff-item-edit.png"))
            print("Captured 09-staff-item-edit.png")

            # 10-staff-history
            staff_page.goto("http://127.0.0.1:8000/staff/history/")
            staff_page.wait_for_load_state("networkidle")
            staff_page.screenshot(path=str(SCREENS_DIR / "10-staff-history.png"))
            print("Captured 10-staff-history.png")

            context_staff.close()

            # Context 3: Student Balance (/me/)
            context_me = browser.new_context(viewport={"width": 1280, "height": 800})
            me_page = context_me.new_page()
            me_page.goto("http://127.0.0.1:8000/me/")
            me_page.fill("input[name=card_uid]", "CARD0001")
            me_page.fill("input[name=pin]", "1111")
            me_page.click("button[type=submit]")
            me_page.wait_for_load_state("networkidle")

            # 11-me
            me_page.screenshot(path=str(SCREENS_DIR / "11-me.png"))
            print("Captured 11-me.png")

            context_me.close()
            browser.close()

        print("All 11 screenshots successfully captured!")

    finally:
        server_proc.terminate()
        server_proc.wait()

if __name__ == "__main__":
    main()
