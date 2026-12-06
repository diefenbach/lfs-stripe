"""/stripe/create-payment-intent/ checks the checkout form like check and pay does, before Stripe is asked for a
payment: the shop's checkout form (``LFS_ONE_PAGE_CHECKOUT_FORM``) and, if the shop asks for it, the confirmation of
the terms. A refused form gets no PaymentIntent, so the card cannot be charged.

Stripe is the boundary: ``stripe.PaymentIntent.create`` is replaced by what Stripe would answer.
"""

import datetime
import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from lfs.cart.models import Cart
from lfs.core.models import Shop
from lfs.voucher.models import RESERVATION_MINUTES, Voucher, VoucherReservation
from lfs.voucher.settings import ABSOLUTE


@pytest.fixture
def stripe_create(mocker):
    return mocker.patch("stripe.PaymentIntent.create", return_value=mocker.Mock(client_secret="pi_test_secret"))


def create_payment_intent(client, **data):
    """Post the check and pay form to /stripe/create-payment-intent/ the way the checkout script does."""
    return client.post(reverse("lfs-stripe:create_payment_intent"), data)


@pytest.fixture
def shop_requires_terms(db):
    def set_to(required: bool) -> None:
        Shop.objects.update(confirm_toc=required)

    return set_to


def test_a_valid_form_gets_the_client_secret(cart_client, stripe_create, shop_requires_terms):
    shop_requires_terms(False)

    response = create_payment_intent(cart_client)

    assert json.loads(response.content) == {"clientSecret": "pi_test_secret"}
    stripe_create.assert_called_once()


def test_unconfirmed_terms_get_no_payment(cart_client, stripe_create, shop_requires_terms):
    shop_requires_terms(True)

    response = create_payment_intent(cart_client)

    assert response.status_code == 422
    assert "confirm_toc" in json.loads(response.content)["errors"]
    stripe_create.assert_not_called()


def test_confirmed_terms_get_the_payment(cart_client, stripe_create, shop_requires_terms):
    shop_requires_terms(True)

    response = create_payment_intent(cart_client, confirm_toc="on")

    assert response.status_code == 200
    stripe_create.assert_called_once()


def test_an_invalid_checkout_form_gets_no_payment(cart_client, stripe_create, shop_requires_terms):
    """Fields of the shop's checkout form count too, e.g. hig's required age confirmation; here a wrong date."""
    shop_requires_terms(False)

    response = create_payment_intent(cart_client, requested_delivery_date="not a date")

    assert response.status_code == 422
    assert "requested_delivery_date" in json.loads(response.content)["errors"]
    stripe_create.assert_not_called()


class TestVoucherReservation:
    """A voucher with a usage limit is reserved for the cart when the customer enters it, for
    ``RESERVATION_MINUTES``. The payment starts here and not in django-lfs's ``process_payment``, so the reservation is
    refreshed here before Stripe is asked, and a voucher that another cart took meanwhile stops the payment."""

    # django-lfs's message in the shop's language (German), which shows that its translation applies.
    USED_UP = "Der Gutschein ist inzwischen aufgebraucht, bitte prüfen Sie Ihre Bestellung."

    @staticmethod
    def enter_voucher(client, **fields) -> Voucher:
        """Create a voucher "TEN" worth 10 and enter it in the checkout, as the customer does."""
        today = datetime.date.today()
        values = {
            "number": "TEN",
            "kind_of": ABSOLUTE,
            "value": 10.0,
            "start_date": today - datetime.timedelta(days=1),
            "end_date": today + datetime.timedelta(days=1),
        }
        voucher = Voucher.objects.create(**(values | fields))
        assert client.post(reverse("lfs_set_voucher"), {"voucher": "TEN"}).json()["is_valid_voucher"] is True
        return voucher

    @staticmethod
    def entered_long_ago() -> datetime.datetime:
        return timezone.now() - datetime.timedelta(minutes=RESERVATION_MINUTES + 1)

    def test_a_voucher_another_cart_took_meanwhile_gets_no_payment(
        self, cart_client, stripe_create, shop_requires_terms
    ):
        shop_requires_terms(False)
        voucher = self.enter_voucher(cart_client, limit=1)
        VoucherReservation.objects.update(created=self.entered_long_ago())
        VoucherReservation.objects.create(voucher=voucher, cart=Cart.objects.create(session="another customer"))

        response = create_payment_intent(cart_client)

        assert response.status_code == 409
        assert json.loads(response.content) == {"reload": True}
        stripe_create.assert_not_called()
        assert [str(m) for m in get_messages(response.wsgi_request)] == [self.USED_UP]
        assert "voucher" not in cart_client.session  # check and pay shows the order without the voucher

    def test_the_own_reservation_is_refreshed_before_the_payment(self, cart_client, stripe_create, shop_requires_terms):
        shop_requires_terms(False)
        self.enter_voucher(cart_client, limit=1)
        entered = timezone.now() - datetime.timedelta(minutes=RESERVATION_MINUTES - 1)
        VoucherReservation.objects.update(created=entered)

        response = create_payment_intent(cart_client)

        assert json.loads(response.content) == {"clientSecret": "pi_test_secret"}
        assert stripe_create.call_args.kwargs["amount"] == 2788
        assert VoucherReservation.objects.get().created > entered

    def test_a_voucher_without_limit_gets_the_payment(self, cart_client, stripe_create, shop_requires_terms):
        shop_requires_terms(False)
        self.enter_voucher(cart_client, limit=None)

        response = create_payment_intent(cart_client)

        assert json.loads(response.content) == {"clientSecret": "pi_test_secret"}
        assert stripe_create.call_args.kwargs["amount"] == 2788
        assert not VoucherReservation.objects.exists()
