"""Envio de e-mail: backend Resend (HTTPS), avisos honestos quando o envio não está disponível e teste no painel."""

import io
import json
from unittest import mock
from urllib import error

from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import send_access_email
from apps.core.email_backends import EmailDeliveryError, ResendEmailBackend

from .factories import CompanyTestCase, add_member, make_user

RESEND = "apps.core.email_backends.request.urlopen"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@override_settings(RESEND_API_KEY="re_teste", DEFAULT_FROM_EMAIL="Loja <nao-responda@loja.test>")
class ResendBackendTests(TestCase):
    def test_posts_message_to_resend_api(self):
        message = EmailMultiAlternatives("Assunto", "Corpo em texto", None, ["pessoa@exemplo.test"],
                                         reply_to=["suporte@loja.test"])
        message.attach_alternative("<p>Corpo</p>", "text/html")
        with mock.patch(RESEND, return_value=_Response(b'{"id": "abc"}')) as urlopen:
            sent = ResendEmailBackend().send_messages([message])
        self.assertEqual(sent, 1)
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.resend.com/emails")
        self.assertEqual(req.get_header("Authorization"), "Bearer re_teste")
        payload = json.loads(req.data)
        self.assertEqual(payload["from"], "Loja <nao-responda@loja.test>")
        self.assertEqual(payload["to"], ["pessoa@exemplo.test"])
        self.assertEqual(payload["subject"], "Assunto")
        self.assertEqual(payload["text"], "Corpo em texto")
        self.assertEqual(payload["html"], "<p>Corpo</p>")
        self.assertEqual(payload["reply_to"], ["suporte@loja.test"])

    def test_rejection_raises_or_is_silent(self):
        def rejected(*args, **kwargs):
            raise error.HTTPError("https://api.resend.com/emails", 403, "Forbidden", {},
                                  io.BytesIO(b'{"message": "The domain is not verified"}'))
        message = EmailMultiAlternatives("A", "B", None, ["pessoa@exemplo.test"])
        with mock.patch(RESEND, side_effect=rejected), self.assertLogs("apps.core.email_backends", "ERROR") as logs:
            with self.assertRaises(EmailDeliveryError):
                ResendEmailBackend().send_messages([message])
            self.assertEqual(ResendEmailBackend(fail_silently=True).send_messages([message]), 0)
        self.assertIn("domain is not verified", logs.output[0])
        self.assertNotIn("pessoa@exemplo.test", " ".join(logs.output))  # destinatário nunca vai para o log

    def test_network_failure(self):
        with mock.patch(RESEND, side_effect=error.URLError("sem rede")), self.assertLogs("apps.core.email_backends"):
            with self.assertRaises(EmailDeliveryError):
                ResendEmailBackend().send_messages([EmailMultiAlternatives("A", "B", None, ["x@exemplo.test"])])


class PasswordResetAvailabilityTests(TestCase):
    def setUp(self):
        self.user = make_user(email="cliente@exemplo.test")

    @override_settings(EMAIL_DELIVERY_AVAILABLE=False)
    def test_without_email_the_page_says_so_and_sends_nothing(self):
        page = self.client.get(reverse("accounts:password_reset"))
        self.assertContains(page, "temporariamente indisponível")
        self.assertNotContains(page, "Enviar link")
        response = self.client.post(reverse("accounts:password_reset"), {"email": "cliente@exemplo.test"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "senha provisória")
        self.assertEqual(len(mail.outbox), 0)

    def test_with_email_the_link_is_sent(self):
        response = self.client.post(reverse("accounts:password_reset"), {"email": "cliente@exemplo.test"})
        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/conta/senha/redefinir/", mail.outbox[0].body)


class AccessEmailTests(CompanyTestCase):
    def test_returns_false_when_unavailable_or_rejected(self):
        user = make_user()
        with override_settings(EMAIL_DELIVERY_AVAILABLE=False):
            self.assertFalse(send_access_email(user))
        with mock.patch("apps.accounts.services.send_mail", side_effect=OSError("smtp bloqueado")), \
                self.assertLogs("apps.accounts.services", "ERROR"):
            self.assertFalse(send_access_email(user))
        self.assertTrue(send_access_email(user))
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(EMAIL_DELIVERY_AVAILABLE=False)
    def test_company_invite_does_not_claim_email_was_sent(self):
        response = self.client.post(reverse("companies:invite"), {
            "full_name": "Nova Pessoa", "email": "nova@exemplo.test", "role": "operator"}, follow=True)
        self.assertContains(response, "não pôde ser enviado")
        self.assertNotContains(response, "Convite enviado")
        self.assertTrue(User.objects.filter(email="nova@exemplo.test").exists())

    @override_settings(EMAIL_DELIVERY_AVAILABLE=False)
    def test_resend_link_reports_failure(self):
        member = add_member(self.company)
        membership = member.memberships.get()
        response = self.client.post(reverse("companies:resend_invite", args=[membership.pk]), follow=True)
        self.assertContains(response, "não pôde ser enviado")


class PlatformEmailTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser(email="root@exemplo.test", password="x-Senha#2026", full_name="Root")
        self.client.force_login(self.root)

    def test_card_and_test_email(self):
        home = self.client.get(reverse("platform:home"))
        self.assertContains(home, "E-mails — recuperação de senha e convites")
        response = self.client.post(reverse("platform:email_test"), follow=True)
        self.assertContains(response, "E-mail de teste enviado para root@exemplo.test")
        self.assertEqual(mail.outbox[0].to, ["root@exemplo.test"])

    @override_settings(EMAIL_DELIVERY_AVAILABLE=False, EMAIL_PROVIDER="")
    def test_not_configured(self):
        home = self.client.get(reverse("platform:home"))
        self.assertContains(home, "RESEND_API_KEY")
        self.assertNotContains(home, "Enviar e-mail de teste")
        response = self.client.post(reverse("platform:email_test"), follow=True)
        self.assertContains(response, "não configurado")
        self.assertEqual(len(mail.outbox), 0)

    def test_provider_rejection_is_shown(self):
        with mock.patch("django.core.mail.send_mail", side_effect=EmailDeliveryError("Resend 403: domínio")):
            response = self.client.post(reverse("platform:email_test"), follow=True)
        self.assertContains(response, "O provedor recusou o envio")

    @override_settings(EMAIL_DELIVERY_AVAILABLE=False)
    def test_access_link_and_invite_report_failure(self):
        user = make_user()
        response = self.client.post(reverse("platform:user_access_link", args=[user.pk]), follow=True)
        self.assertContains(response, "não pôde ser enviado")
        response = self.client.post(reverse("platform:user_invite"), {
            "full_name": "Convidado", "email": "convidado@exemplo.test"}, follow=True)
        self.assertContains(response, "não pôde ser enviado")
