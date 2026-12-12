"""Run explicitly with manage.py test core.tests.browser and Playwright Chromium."""

import os
import re
import uuid
from pathlib import Path

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core import mail as mailbox
from django.test import override_settings
from playwright.sync_api import sync_playwright


@override_settings(
    MEDIA_URL="/media/",
    ACCOUNT_EMAIL_VERIFICATION="mandatory",
    SUPPLIER_EMAIL_ENABLED=True,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class BuyerJourney(StaticLiveServerTestCase):
    def test_two_account_purchase(self):
        root = self.live_server_url
        errors = []
        pw = "Local-" + uuid.uuid4().hex + "!"

        def mail(to, needle):
            return next(
                m.body for m in mailbox.outbox if to in m.to and needle in m.body
            )

        def follow(p, addr, needle):
            body = mail(addr, needle)
            url = next(
                link for link in re.findall("https?://[^\\s]+", body) if needle in link
            )
            assert url.startswith(root + "/")
            p.goto(url)

        def fill(p, **fields):
            for k, v in fields.items():
                p.fill("[name=" + k + "]", str(v))

        def submit(p):
            p.locator(
                "main form button.primary, .auth-form button:not([type=button])"
            ).first.click()

        def login(p, addr, password):
            p.goto(root + "/accounts/login/")
            fill(p, login=addr, password=password)
            submit(p)
            p.wait_for_url("**/dashboard/")

        def signup(b, who):
            addr = who.lower() + uuid.uuid4().hex[:7] + "@example.com"
            p = b.new_page(viewport=dict(width=1270, height=870))
            p.set_default_timeout(12000)
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on(
                "response",
                lambda r: errors.append((r.status, r.url)) if r.status >= 500 else None,
            )
            p.goto(root + "/")
            p.get_by_text("Create account", exact=True).first.click()
            fill(
                p,
                full_name=who + " Tester",
                email=addr,
                password=pw,
                confirm_password=pw,
            )
            submit(p)
            fill(p, company_name="Copper Works")
            submit(p)
            follow(p, addr, "confirm-email/")
            p.locator(".auth-form form button").first.click()
            if "/dashboard/" not in p.url:
                login(p, addr, pw)
            return p, addr

        def nav(p, path):
            p.click('aside a[href="/' + path + '/"]')

        def check(p, name):
            p.wait_for_load_state("load")
            for w in [320, 390, 768, 1024, 1440, 1920]:
                p.set_viewport_size(dict(width=w, height=820))
                self.assertLessEqual(
                    p.evaluate("document.documentElement.scrollWidth"), w, name
                )
            p.set_viewport_size(dict(width=1270, height=870))

        with sync_playwright() as driver:
            b = driver.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
            p, owner = signup(b, "Owner")
            p.get_by_text("Add product", exact=True).click()
            fill(
                p,
                name="Hinges",
                sku="H9",
                current_stock=4,
                reorder_point=10,
                reorder_quantity=100,
                unit_cost="2.50",
            )
            p.select_option("[name=category]", "component")
            submit(p)
            nav(p, "dashboard")
            p.get_by_text("Reorder", exact=True).click()
            p.get_by_text("Add supplier", exact=True).click()
            recipient = "mill" + uuid.uuid4().hex[:6] + "@example.com"
            fill(p, name="Mill", country="India", contact_email=recipient)
            submit(p)
            assert p.input_value("[name=quantity]") == "100"
            submit(p)
            p.get_by_text("Receive", exact=True).first.click()
            receipt = p.url
            p.get_by_text("Contact supplier").click()
            check(p, "message")
            p.check("[name=confirm]")
            p.get_by_text("Send email", exact=True).click()
            assert "100 units outstanding" in mail(recipient, "Hinges")
            nav(p, "locations")
            fill(p, name="West")
            p.get_by_text("Add location", exact=True).click()
            p.locator("summary").first.click()
            p.select_option("[name=item]", index=1)
            p.select_option("[name=destination]", index=1)
            fill(p, quantity=3)
            check(p, "locations")
            p.get_by_text("Move stock", exact=True).click()
            p.get_by_text("West · 3", exact=True).wait_for()
            p.goto(receipt)
            p.select_option("[name=warehouse]", index=1)
            fill(p, quantity=40)
            p.click('button:has-text("Confirm receipt")')
            p.get_by_text("+40 units", exact=True).wait_for()
            nav(p, "locations")
            p.get_by_text("West · 43", exact=True).wait_for()
            other, addr = signup(b, "Colleague")
            nav(p, "team")
            fill(p, email=addr)
            p.click('button:has-text("Create invite")')
            code = p.locator("code").inner_text()
            check(p, "team")
            nav(other, "team")
            fill(other, code=code)
            other.get_by_text("Join", exact=True).click()
            other.wait_for_url("**/dashboard/")
            other.goto(receipt)
            assert other.locator(".receipt-form").count() == 0
            other.get_by_text("Only editors can receive stock.").wait_for()
            p.reload()
            p.get_by_text("Remove", exact=True).click()
            other.reload()
            assert "Hinges" not in other.inner_text("body")
            fill(p, email=addr)
            p.select_option("[name=role]", "editor")
            p.click('button:has-text("Create invite")')
            code = p.locator("code").inner_text()
            other.goto(root + "/team/")
            fill(other, code=code)
            other.get_by_text("Join", exact=True).click()
            other.wait_for_url("**/dashboard/")
            other.goto(receipt)
            other.set_viewport_size(dict(width=390, height=844))
            assert other.input_value("[name=quantity]") == "60"
            other.click('button:has-text("Confirm receipt")')
            other.get_by_text("+60 units", exact=True).wait_for()
            nav(p, "products")
            assert "104" in p.inner_text("tbody")
            with p.expect_download() as result:
                p.locator("[download]").first.click()
            assert "104" in Path(result.value.path()).read_text()
            p.click('button[aria-label="Log out"]')
            p.goto(root + "/accounts/password/reset/")
            fill(p, email=owner)
            submit(p)
            follow(p, owner, "reset/key/")
            updated = "Changed-Temp-3748!"
            fill(p, password1=updated, password2=updated)
            submit(p)
            login(p, owner, updated)
            assert not errors
            b.close()
