import io
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from decimal import Decimal as D
from threading import Barrier
from urllib.parse import urlencode

import jdatetime
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounting import counter_reports, counter_services, vault_services
from accounting.documents import Document, DocumentRevision, PanelStatus
from accounting.models import Audit
from accounting.vault_models import ExternalFund, VaultAccount, VaultAllocation, VaultChange, VaultEvent, VaultRule
from shop.models import Customer, Movement, Piece
from shop.presentation import TEHRAN, jalali_date, local_minute

from .test_counter import CounterFixture


class RevisionTests(CounterFixture, TestCase):
    def revise(self, document, terms, **changes):
        return counter_services.post(
            terms | dict(request_key=uuid.uuid4(), reason="اصلاح سند") | changes, self.manager,
            verify_review=lambda *_: None, previous_id=document.pk,
        )

    def test_same_amount_uses_original_execution_and_preserves_stock_history(self):
        piece = self.piece()
        terms = self.terms("sale", [self.sell(piece)])
        original = self.post(terms)
        execution = counter_services.resolve(original.pk, self.manager, PanelStatus.DONE, D(11000000))
        movements = Movement.objects.filter(piece=piece).count()
        revised = self.revise(original, terms, gram_rate=D(11000000), rows=[self.sell(piece, weight="10")])
        self.assertEqual(revised.code, original.code)
        self.assertEqual(revised.amount, original.amount)
        self.assertEqual(revised.revision.previous, original)
        self.assertEqual(revised.panel_events.get().execution, execution)
        self.assertEqual(revised.panel_events.get().profit, D(-5500000))
        self.assertEqual(Movement.objects.filter(piece=piece).count(), movements)
        self.assertEqual(revised.lines.get().code, original.lines.get().code)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("accounting:document-receipt", args=[original.pk])), original.code)
        self.assertEqual(list(counter_reports.documents({"q": original.code})), [revised])
        self.assertEqual(list(counter_reports.documents({"history": "previous"})), [original])

    def test_piece_swap_uses_implicit_location_and_reconciliation(self):
        first, second = self.piece(), self.piece()
        terms = self.terms("sale", [self.sell(first)], panel=PanelStatus.DONE)
        original = self.post(terms)
        revised = self.revise(original, terms, rows=[self.sell(second, weight="12")])
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.available, first.location_id, second.available), (True, self.location.pk, False))
        self.assertEqual(revised.panel_events.get().status, PanelStatus.MATCH)
        with self.assertRaises(ValidationError):
            counter_services.resolve(revised.pk, self.manager, PanelStatus.DONE, D(12000000))
        result = counter_services.resolve(revised.pk, self.manager, PanelStatus.DONE, D(12000000),
                                          reference="TX-01", note="اختلاف تسویه شد")
        self.assertEqual((result.rate, result.reference), (D(12000000), "TX-01"))
        reverse = counter_services.reverse_document(revised.pk, self.manager, reason="ابطال معامله")
        self.assertEqual(reverse.amount, -revised.amount)
        self.assertEqual(reverse.panel_for_reconciliation, result)
        self.assertEqual(list(counter_reports.documents({"history": "queue", "status": "match"})), [revised])
        counter_services.resolve(revised.pk, self.manager, PanelStatus.SKIPPED, None,
                                 reference="TX-02", note="وجه به پنل بازگشت")
        self.assertFalse(counter_reports.documents({"history": "queue", "status": "match"}).exists())
        self.assertFalse(Document.active().exists())

    def test_buy_edit_keeps_sold_piece_when_stock_terms_are_unchanged(self):
        original_buy = self.buy()
        terms = self.terms("buy", [original_buy])
        original = self.post(terms)
        line = original.lines.get()
        sale = self.post(self.terms("sale", [self.sell(line.piece)]))
        row = original_buy | {"previous_line": line.pk, "entered_weight": D(15)}
        revised = self.revise(original, terms, rows=[row])
        self.assertEqual(revised.lines.get().piece_id, line.piece_id)
        with self.assertRaises(ValidationError) as caught:
            self.revise(revised, terms, rows=[row | {"previous_line": revised.lines.get().pk, "net_weight": D(17)}])
        self.assertEqual(caught.exception.error_list[0].params["document"], sale.pk)

    def test_mixed_report_xlsx_and_drilldown_use_same_active_document_and_tehran_day(self):
        today = timezone.localdate(timezone=TEHRAN)
        gold = self.piece()
        coin = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED)
        midnight = datetime.combine(today, time.min, TEHRAN)
        terms = self.terms("sale", [self.sell(gold), self.sell(coin, fee="250000")], traded_at=midnight)
        original = self.post(terms)
        latest = self.revise(original, terms, adjustment=D(100000))
        self.post(self.terms("buy", [self.buy(intake=False)], traded_at=midnight - timedelta(seconds=1)))
        self.client.force_login(self.manager)
        report_url = reverse("accounting:reports")
        report = self.client.get(report_url)
        self.assertEqual(report.context["metrics"][0][1], latest.amount)
        self.assertEqual(report.context["metrics"][1][1], 0)
        self.assertEqual(report.context["metrics"][-1][1], 1)
        self.assertEqual(list(self.client.get(report.context["metrics"][0][3]).context["page"]), [latest])
        for kind in Piece.Kind.values:
            response = self.client.get(reverse("accounting:log"), {"kind": kind, "direction": "sale", "q": original.code})
            self.assertEqual(list(response.context["page"]), [latest])
        export = self.client.get(report_url, {"export": "xlsx"})
        book = load_workbook(io.BytesIO(b"".join(export.streaming_content)), read_only=True)
        self.assertEqual(list(book["خلاصه"].values)[1][2], latest.amount)
        self.assertEqual(list(book["اسناد فروشگاه"].values)[1][4], latest.amount)
        self.assertEqual(len(list(book["اسناد فروشگاه"].values)), 2)

    def test_web_correction_roundtrip_and_wrong_kind_scan(self):
        piece = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED)
        terms = self.terms("sale", [self.sell(piece, fee="500000")])
        self.client.force_login(self.manager)
        lookup = self.client.get(reverse("accounting:piece-search"), {"q": piece.code, "kind": "gold"}).json()
        self.assertFalse(lookup["pieces"])
        self.assertEqual(lookup["different_kind"]["kind"], "coin")
        direct = self.client.get(reverse("accounting:entry", args=["sale"]), {"code": piece.code})
        self.assertEqual(direct.context["rows"][0]["kind"].value(), Piece.Kind.COIN)
        original = self.post(terms)
        next_url = reverse("accounting:reports") + "?period=last7&tab=store"
        edit = reverse("accounting:edit", args=[original.pk])
        self.assertContains(self.client.get(edit + "?" + urlencode({"next": next_url})), piece.code)
        draft = uuid.uuid4()
        data = {
            "request_key": draft, "mobile": original.customer_mobile, "full_name": original.customer_name,
            "traded_date": jalali_date(original.traded_at), "traded_time": local_minute(original.traded_at),
            "gram_rate": "11000000", "panel": "pending", "reason": "اصلاح نرخ", "next": next_url,
            "rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 1, "rows-0-code": piece.code, "rows-0-kind": "coin",
            "rows-0-coin_adjustment": "500000",
        }
        review = reverse("accounting:review", args=[draft])
        self.assertRedirects(self.client.post(edit, data), review)
        preview = self.client.get(review)
        self.assertContains(preview, "تغییرات سند")
        self.assertContains(self.client.get(preview.context["back"]), "اصلاح نرخ")
        done = self.client.post(review, {}, follow=True)
        self.assertContains(done, "بازگشت به فهرست یا گزارش")
        self.assertEqual(done.context["next"], next_url)
        self.assertEqual(DocumentRevision.objects.count(), 1)


class VaultFixture:
    def setUp(self):
        super().setUp()
        self.actor = get_user_model().objects.create_superuser("vault-manager", password="secret")
        self.customer = Customer.objects.create(full_name="سارا احمدی", mobile="09121234567", mobile_key="09121234567",
                                                national_id="0123456789")
        self.account = VaultAccount.objects.create(customer=self.customer, actor=self.actor)
        self.rule = vault_services.set_rule(self.actor, duration=2, unit=VaultRule.Unit.MONTHS, penalty_rate=D(2000000))
        self.now = timezone.localdate(timezone=TEHRAN)

    def deposit(self, grams, day):
        data = dict(effective_date=day, effective_time=time.min, amount=D(grams) * D(10000000), rate=D(10000000))
        return self.post_vault(VaultEvent.Kind.DEPOSIT, data)

    def post_vault(self, kind, data):
        request_key, token = self.review_vault(kind, data)
        return vault_services.confirm(self.account, self.actor, kind, data, request_key, token)

    def review_vault(self, kind, data):
        request_key = uuid.uuid4()
        priced = vault_services.quote(self.account, kind, data)
        return request_key, vault_services.review_token(self.account, self.actor, request_key, data, priced)

    def withdrawal(self, grams, **options):
        return dict(grams=D(grams), rate=D(10000000), effective_date=self.now, effective_time=time.min) | options


class VaultTests(VaultFixture, TestCase):
    def test_acceptance_fifo_and_zero_override(self):
        older = self.deposit(30, self.now - timedelta(days=95))
        recent = self.deposit(50, self.now - timedelta(days=32))
        for grams, early, remaining in ((30, 0, 50), (60, 30, 20), (80, 50, 0)):
            quote = vault_services.quote(self.account, VaultEvent.Kind.WITHDRAW, self.withdrawal(grams))
            self.assertEqual((quote.free, quote.early, quote.balance), (30, early, remaining))
            self.assertEqual(quote.suggested_penalty, early * D(2000000))
        for penalty in (6000000, 0, 700000000):
            quote = vault_services.quote(
                self.account, VaultEvent.Kind.WITHDRAW, self.withdrawal(60, penalty=D(penalty), penalty_reason="تصمیم مدیر"),
            )
            self.assertEqual(quote.net, max(600000000 - penalty, 0))
            self.assertEqual(quote.receivable, max(penalty - 600000000, 0))
        with self.assertRaises(ValidationError):
            vault_services.quote(self.account, VaultEvent.Kind.WITHDRAW, self.withdrawal(81))
        payload = self.withdrawal(60, penalty=D(0), penalty_reason="تصمیم مدیر")
        key, token = self.review_vault(VaultEvent.Kind.WITHDRAW, payload)
        event = vault_services.confirm(self.account, self.actor, VaultEvent.Kind.WITHDRAW, payload, key, token)
        self.assertEqual(vault_services.confirm(self.account, self.actor, VaultEvent.Kind.WITHDRAW, payload, key, token), event)
        self.assertEqual(list(event.allocations.order_by("pk").values_list("deposit_id", "grams", "early")),
                         [(older.pk, D(30), False), (recent.pk, D(30), True)])
        self.assertEqual((event.balance, event.penalty, event.suggested_penalty, event.actor_name),
                         (D(20), D(0), D(60000000), self.actor.username))
        with self.assertRaises(DatabaseError), transaction.atomic():
            VaultEvent.objects.filter(pk=event.pk).update(net=0)

    def test_maturity_rounding_old_rule_and_stale_preview(self):
        old_day = jdatetime.date(1404, 10, 30).togregorian()
        last_esfand = jdatetime.date(1404, 12, 29).togregorian()
        self.assertEqual(vault_services.maturity_date(old_day, self.rule), last_esfand)
        deposit = self.deposit(30, old_day)
        next_rule = vault_services.set_rule(self.actor, duration=1, unit=VaultRule.Unit.DAYS, penalty_rate=D(5))
        self.assertEqual(deposit.rule, self.rule)
        self.assertEqual(vault_services.balances(self.account, last_esfand - timedelta(days=1))["locked"], 30)
        self.assertEqual(vault_services.balances(self.account, last_esfand)["free"], 30)
        payload = dict(effective_date=self.now, effective_time=None, amount=D(10000), rate=D(3000000))
        key, token = self.review_vault(VaultEvent.Kind.DEPOSIT, payload)
        vault_services.set_rule(self.actor, duration=6, unit=VaultRule.Unit.DAYS, penalty_rate=next_rule.penalty_rate)
        with self.assertRaisesMessage(ValidationError, "قانون"):
            vault_services.confirm(self.account, self.actor, VaultEvent.Kind.DEPOSIT, payload, key, token)
        event = self.post_vault(VaultEvent.Kind.DEPOSIT, payload)
        self.assertEqual((event.grams, event.net, event.change), (D(".0033"), D(9900), D(100)))
        self.assertEqual(event.maturity, self.now + timedelta(days=6))
        with self.assertRaises(ValidationError):
            self.deposit(1, old_day - timedelta(days=1))

    def test_four_decimal_deposits_and_external_fund_movements(self):
        self.client.force_login(self.actor)
        for name in ("صندوق داداشی", "صندوق تقی‌پور"):
            self.assertRedirects(self.client.post(reverse("vault-settings"), {"action": "fund", "name": name}),
                                 reverse("vault-settings"))
        first, second = ExternalFund.objects.order_by("pk")
        base_url = reverse("vault-operation", args=[self.account.public_id, "deposit"])
        date = jalali_date(self.now)

        def post_operation(url, **values):
            payload = dict(effective_date=date, effective_time="۰۰:۰۰", request_key=uuid.uuid4(), **values)
            preview = self.client.post(url, payload | {"operation": "preview"})
            self.assertTrue(preview.context["token"], preview.context["form"].errors)
            response = self.client.post(url, payload | {"operation": "confirm", "token": preview.context["token"]},
                                        follow=True)
            self.assertContains(response, "رسید")
            event = response.context["event"]
            self.assertRegex(event.code, r"^V-[1-9][0-9]{13}$")
            self.assertTrue(response.redirect_chain[0][0].endswith(f"/{event.code}/"))
            return event

        cash = post_operation(base_url, amount="۴۰۰٬۰۰۰٬۰۰۰", rate="۲۶٬۵۳۷٬۱۰۰", external_fund=first.pk)
        self.assertEqual((cash.grams, cash.change), (D("15.0732"), D(984)))
        gold = post_operation(base_url + "?mode=gold", grams="۵٫۳۲۰۱", external_fund=second.pk)
        self.assertTrue(gold.direct_gold)
        self.assertEqual((gold.grams, gold.rate, gold.net), (D("5.3201"), D(0), D(0)))
        withdrawal = post_operation(reverse("vault-operation", args=[self.account.public_id, "withdraw"]),
                                    grams="۴٫۰۰۰۱", rate="۲۶٬۵۳۷٬۱۰۰", external_fund=second.pk)
        self.assertEqual(withdrawal.allocations.get().deposit, cash)
        self.assertEqual(len({cash.code, gold.code, withdrawal.code}), 3)
        overview = self.client.get(reverse("vault"))
        self.assertEqual(overview.context["page"][0].current_balance, D("16.3932"))
        self.assertEqual({fund.pk: fund.held for fund in overview.context["funds"]},
                         {first.pk: D("15.0732"), second.pk: D("1.3200")})
        self.assertContains(overview, "حساب‌های صندوق")
        self.assertNotContains(overview, 'aria-label="حسابداری"')

    def test_vault_directory_view_persists_through_search_and_pagination(self):
        self.client.force_login(self.actor)
        url = reverse("vault")
        self.assertContains(self.client.get(url), 'class="responsive-table vault-account-table"')

        customers = Customer.objects.bulk_create([
            Customer(full_name=f"حساب آزمایشی {index:02}", mobile=f"091211200{index:02}",
                     mobile_key=f"091211200{index:02}")
            for index in range(26)
        ])
        VaultAccount.objects.bulk_create(VaultAccount(customer=customer, actor=self.actor) for customer in customers)
        response = self.client.get(url, {"q": "آزمایشی", "view": "rows"})
        self.assertContains(response, 'class="responsive-table vault-account-table"')
        self.assertContains(response, "view=rows&amp;page=2")
        self.assertEqual(len(response.context["page"]), 25)
        page_two = self.client.get(url, {"q": "آزمایشی", "view": "rows", "page": 2})
        self.assertContains(page_two, "حساب آزمایشی 25")
        self.assertNotContains(page_two, "حساب آزمایشی 00")

        self.assertContains(self.client.get(url, {"q": self.customer.mobile_key}), "vault-account-table")
        cards = self.client.get(url, {"q": "آزمایشی", "view": "cards"})
        self.assertContains(cards, 'class="panel vault-profile"')
        self.assertNotContains(cards, "vault-account-table")
        self.assertContains(self.client.get(url), 'class="panel vault-profile"')

    def test_manager_corrects_and_recovers_vault_entries_and_account(self):
        day = self.now - timedelta(days=95)
        deposit = self.deposit(10, day)
        withdrawal = self.post_vault(VaultEvent.Kind.WITHDRAW, self.withdrawal(4))
        manager = get_user_model().objects.create_user("branch-manager")
        manager.groups.add(Group.objects.get(name="managers"))
        self.client.force_login(manager)

        def operation(event, action):
            return reverse("vault-change-event", args=[self.account.public_id, event.code, action])

        account_url = reverse("vault-account", args=[self.account.public_id])
        history_url = reverse("vault-history")
        national_id = "۰۱۲۳۴۵۶۷۸۹"
        self.assertContains(self.client.get(reverse("vault")), national_id)
        self.assertContains(self.client.get(reverse("vault"), {"view": "cards"}), national_id)
        self.assertContains(self.client.get(account_url), national_id)
        data = dict(effective_date=jalali_date(day), effective_time="00:00", amount="۱۲۰٬۰۰۰٬۰۰۰", rate="۱۰٬۰۰۰٬۰۰۰",
                    reason="اصلاح مبلغ رسید")
        response = self.client.post(operation(deposit, "edit"), data, follow=True)
        self.assertContains(response, "اصلاح تراکنش")
        edited = response.context["change"]
        self.assertEqual((edited.actor, edited.before_event, edited.after_event.grams), (manager, deposit, D(12)))
        current_deposit = edited.after_event
        current_withdrawal = self.account.events.current().first()
        self.assertEqual((current_withdrawal.balance, current_withdrawal.net), (D(8), withdrawal.net))
        self.assertEqual(current_withdrawal.allocations.get().deposit, current_deposit)
        self.assertEqual(vault_services.balances(self.account, self.now)["total"], D(8))
        self.assertContains(self.client.get(history_url), "اصلاح تراکنش")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT entity, before_event->>'grams', after_event->>'grams'
                FROM logs.vault_change WHERE change_id=%s ORDER BY id
            """, [edited.pk])
            records = cursor.fetchall()
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0], ("change", "10.0000", "12.0000"))
        with self.assertRaises(DatabaseError), transaction.atomic():
            VaultChange.objects.filter(pk=edited.pk).update(reason="پاک کردن")

        refused = self.client.post(operation(current_deposit, "remove"), {"reason": "حذف اشتباه"})
        self.assertContains(refused, "کسری موجودی")
        self.assertEqual(self.account.events.current().count(), 2)
        self.assertEqual(VaultChange.objects.count(), 1)

        removed = self.client.post(operation(current_withdrawal, "remove"), {"reason": "حذف برداشت"}, follow=True)
        self.assertContains(removed, "حذف تراکنش")
        self.assertEqual(vault_services.balances(self.account, self.now)["total"], D(12))
        restored = self.client.post(reverse("vault-change-detail", args=[removed.context["change"].pk]),
                                    {"reason": "بازیابی برداشت"}, follow=True)
        self.assertContains(restored, "بازیابی")
        self.assertEqual(vault_services.balances(self.account, self.now)["total"], D(8))

        self.client.post(reverse("vault-change-detail", args=[edited.pk]), {"reason": "بازگردانی مبلغ"}, follow=True)
        self.assertEqual(vault_services.balances(self.account, self.now)["total"], D(6))
        self.assertEqual(VaultEvent.objects.get(pk=deposit.pk).grams, D(10))
        self.assertEqual(VaultEvent.objects.get(pk=withdrawal.pk).net, withdrawal.net)
        self.assertEqual(sum(counter_reports.vault_events(day, self.now).values_list("grams", flat=True)), D(14))

        archive_url = reverse("vault-archive", args=[self.account.public_id])
        archived = self.client.post(archive_url, {"reason": "حذف حساب تکراری"}, follow=True)
        self.assertContains(archived, "حذف حساب")
        self.assertNotContains(self.client.get(reverse("vault")), national_id)
        self.assertFalse(counter_reports.vault_events(day, self.now).exists())
        self.assertEqual(self.client.get(reverse("vault-operation", args=[self.account.public_id, "deposit"])).status_code, 404)
        self.assertContains(self.client.get(account_url), "این حساب حذف شده است.")
        self.client.post(reverse("vault-change-detail", args=[archived.context["change"].pk]),
                         {"reason": "بازگردانی حساب"}, follow=True)
        self.assertContains(self.client.get(reverse("vault")), national_id)
        self.assertEqual(vault_services.balances(self.account, self.now)["total"], D(6))
        self.assertEqual(self.client.get(reverse("vault-change-detail", args=[edited.pk])).status_code, 200)

    def test_manager_can_create_both_staff_roles_and_viewer_cannot_modify(self):
        manager = get_user_model().objects.create_user("branch-team-lead")
        group = Group.objects.get(name="managers")
        manager.groups.add(group)
        self.client.force_login(manager)
        url = reverse("users-manage")
        for role, username in (("manager", "created-manager"), ("viewer", "created-viewer")):
            password = "Shahkar-vq7-Run54"
            response = self.client.post(url, {
                "role": role, "username": username, "first_name": "کاربر",
                "password1": password, "password2": password,
            })
            self.assertRedirects(response, url)
            created = get_user_model().objects.get(username=username)
            self.assertTrue(created.check_password(password))
            self.assertFalse(created.is_superuser)
            self.assertEqual(created.groups.filter(name="managers").exists(), role == "manager")
            audit = Audit.objects.get(action="shop_user_created", details__user_id=created.pk)
            self.assertEqual(audit.actor, manager)
            self.assertNotIn(password, str(audit.details))

        event = self.deposit(1, self.now)
        self.client.force_login(get_user_model().objects.get(username="created-viewer"))
        for forbidden in (
            url, reverse("vault-archive", args=[self.account.public_id]),
            reverse("vault-change-event", args=[self.account.public_id, event.code, "edit"]),
            reverse("vault-change-event", args=[self.account.public_id, event.code, "remove"]),
            reverse("piece-edit", args=["unavailable"]), reverse("piece-delete", args=["unavailable"]),
        ):
            self.assertEqual(self.client.post(forbidden, {"reason": "غیرمجاز"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("vault-history")).status_code, 403)
        self.assertFalse(VaultChange.objects.exists())

    def test_vault_club_permissions_review_receipt_and_reports(self):
        viewer = get_user_model().objects.create_user("plain")
        self.client.force_login(viewer)
        for url in (reverse("vault"), reverse("vault-settings"), reverse("vault-account", args=[self.account.public_id]),
                    reverse("vault-operation", args=[self.account.public_id, "deposit"]),
                    reverse("accounting:reports") + "?tab=vault&export=xlsx"):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.actor)
        enroll = reverse("vault-register")
        self.assertRedirects(self.client.post(enroll, {"mobile": "۰۹۱۲۱۲۳۴۵۶۷"}),
                             reverse("vault-account", args=[self.account.public_id]))
        club = Customer.objects.create(full_name="رضا احمدی", mobile="09121234566", mobile_key="09121234566")
        self.assertContains(self.client.post(enroll, {"mobile": club.mobile_key}), club.full_name)
        conflict = self.client.post(enroll, {"operation": "confirm", "full_name": club.full_name,
                                            "mobile": club.mobile_key, "national_id": self.customer.national_id})
        self.assertContains(conflict, "مطابقت ندارند")
        self.assertEqual(VaultAccount.objects.count(), 1)
        self.deposit(3, self.now - timedelta(days=3))
        account = self.client.get(reverse("vault-account", args=[self.account.public_id]))
        self.assertEqual(account.context["trend"][-1][1], D(3))
        self.assertEqual(account.context["trend"][-2][1], D(3))
        url = reverse("vault-operation", args=[self.account.public_id, "withdraw"])
        payload = dict(effective_date=jalali_date(self.now), effective_time="۰۰:۰۰", rate="۱۰۰۰۰۰۰۰",
                       grams="۱", request_key=uuid.uuid4(), penalty="۰", penalty_reason="تصمیم مدیر")
        preview = self.client.post(url, payload | {"operation": "preview"})
        self.assertContains(preview, "بازبینی برداشت")
        result = self.client.post(url, payload | {"operation": "confirm", "token": preview.context["token"]}, follow=True)
        self.assertContains(result, "رسید برداشت")
        self.assertEqual(result.context["event"].net, D(10000000))
        report = self.client.get(reverse("accounting:reports"), {"tab": "vault"})
        self.assertEqual([metric[1] for metric in report.context["metrics"]][:4], [3, 2, 0, 1])
        detail = self.client.get(report.context["metrics"][3][3])
        self.assertEqual(list(detail.context["page"]), [result.context["event"]])
        export = self.client.get(reverse("accounting:reports"), {"tab": "vault", "export": "xlsx"})
        book = load_workbook(io.BytesIO(b"".join(export.streaming_content)), read_only=True)
        self.assertEqual(list(book["خلاصه"].values)[1][2:6], (3, 2, 0, 1))


class RevisionAndVaultRaceTests(CounterFixture, VaultFixture, TransactionTestCase):
    def parallel(self, run, submissions):
        barrier = Barrier(2)

        def attempt(data):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return run(data)
            except ValidationError:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(attempt, submissions))

    def test_concurrent_revisions_commit_only_one_version(self):
        piece = self.piece()
        terms = self.terms("sale", [self.sell(piece)])
        original = self.post(terms)

        def revise(adjustment):
            data = terms | dict(request_key=uuid.uuid4(), reason="اصلاح", adjustment=D(adjustment))
            return counter_services.post(data, self.manager, previous_id=original.pk, verify_review=lambda *_: None)

        result = self.parallel(revise, (1, 2))
        self.assertEqual(sum(event is not None for event in result), 1)
        self.assertEqual(DocumentRevision.objects.count(), 1)
        self.assertEqual(Document.active().count(), 1)
        self.assertEqual(Movement.objects.filter(piece=piece, kind=Movement.Kind.SALE).count(), 1)

    def test_concurrent_withdrawals_never_consume_same_grams(self):
        self.deposit(80, self.now - timedelta(days=95))
        terms = self.withdrawal(60)
        submissions = [self.review_vault(VaultEvent.Kind.WITHDRAW, terms) for _ in range(2)]

        def withdraw(confirmation):
            return vault_services.confirm(self.account, self.actor, VaultEvent.Kind.WITHDRAW, terms, *confirmation)

        results = self.parallel(withdraw, submissions)
        self.assertEqual(sum(event is not None for event in results), 1)
        self.assertEqual(VaultAllocation.objects.get().grams, 60)
        self.assertEqual(self.account.events.first().balance, 20)
