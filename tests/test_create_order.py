"""/stripe/create-order/ creates a paid order only for a PaymentIntent that Stripe confirms as paid for this cart.

Stripe is the boundary: ``stripe.PaymentIntent.retrieve`` is replaced by what Stripe would answer.
"""

from decimal import Decimal

import pytest
import stripe
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from lfs.cart.models import Cart
from lfs.order.models import Order
from lfs.order.settings import PAID

SHOP = "Test shop"


def intent(status: str = "succeeded", amount: int = 3788, currency: str = "eur", cart: Cart | None = None, **metadata):
    """Return a PaymentIntent as Stripe sends it back."""
    cart = cart or Cart.objects.get()
    return stripe.PaymentIntent.construct_from(
        {
            "id": "pi_test",
            "object": "payment_intent",
            "status": status,
            "amount": amount,
            "currency": currency,
            "metadata": {"cart_id": f"{SHOP}, {cart.id}", **metadata},
        },
        "sk_test",
    )


def create_order(client, mocker, answer, payment_intent_id: str | None = "pi_test"):
    """Post to /stripe/create-order/ the way the checkout script does, with Stripe answering ``answer``."""
    mocker.patch("stripe.PaymentIntent.retrieve", return_value=answer)
    mocker.patch("stripe.PaymentIntent.modify")
    data = {"payment_intent_id": payment_intent_id} if payment_intent_id else {}
    return client.post(reverse("lfs-stripe:create_order"), data)


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
def test_paid_intent_of_the_cart_creates_a_paid_order(cart_client, mocker):
    response = create_order(cart_client, mocker, intent())

    assert response.status_code == 200
    order = Order.objects.get()
    assert order.state == PAID
    assert Decimal(str(order.price)) == Decimal("37.88")  # a float in django-lfs 1.x, a Decimal from 2.0 on


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
def test_without_a_payment_intent_no_order_is_created(cart_client, mocker):
    response = create_order(cart_client, mocker, intent(), payment_intent_id=None)

    assert response.status_code == 400
    assert not Order.objects.exists()
    assert mail.outbox == []


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"status": "requires_payment_method"}, id="not paid"),
        pytest.param({"status": "processing"}, id="still processing"),
        pytest.param({"amount": 100}, id="smaller amount"),
        pytest.param({"currency": "usd"}, id="other currency"),
    ],
)
def test_intent_that_does_not_pay_the_cart_creates_no_order(cart_client, mocker, answer):
    response = create_order(cart_client, mocker, intent(**answer))

    assert response.status_code == 400
    assert not Order.objects.exists()
    assert mail.outbox == []


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
def test_intent_of_another_cart_creates_no_order(cart_client, mocker):
    other = Cart.objects.create(session="other")
    response = create_order(cart_client, mocker, intent(cart=other))

    assert response.status_code == 400
    assert not Order.objects.exists()


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
def test_intent_that_already_paid_an_order_creates_no_second_one(cart_client, mocker):
    response = create_order(cart_client, mocker, intent(order_number=f"{SHOP}, 1001"))

    assert response.status_code == 400
    assert not Order.objects.exists()


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
def test_unknown_intent_creates_no_order(cart_client, mocker, caplog):
    mocker.patch("stripe.PaymentIntent.retrieve", side_effect=stripe.InvalidRequestError("No such payment_intent", "id"))

    response = cart_client.post(reverse("lfs-stripe:create_order"), {"payment_intent_id": "pi_forged"})

    assert response.status_code == 400
    assert not Order.objects.exists()
    assert {r.levelname for r in caplog.records if r.name == "lfs.stripe"} == {"WARNING"}


def levels(caplog) -> set[str]:
    """Return the levels logged by lfs-stripe."""
    return {record.levelname for record in caplog.records if record.name == "lfs.stripe"}


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"amount": 100}, id="smaller amount"),
        pytest.param({"currency": "usd"}, id="other currency"),
        pytest.param({"order_number": f"{SHOP}, 1001"}, id="already used"),
    ],
)
def test_paid_intent_that_does_not_fit_is_logged_as_error(cart_client, mocker, caplog, answer):
    """Stripe took the money but there is no order: the shop must hear of it (Sentry reports errors)."""
    create_order(cart_client, mocker, intent(**answer))

    assert "ERROR" in levels(caplog)


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
def test_stripe_not_answering_is_logged_as_error(cart_client, mocker, caplog):
    mocker.patch("stripe.PaymentIntent.retrieve", side_effect=stripe.APIConnectionError("Stripe unreachable"))

    response = cart_client.post(reverse("lfs-stripe:create_order"), {"payment_intent_id": "pi_test"})

    assert response.status_code == 400
    assert not Order.objects.exists()
    assert "ERROR" in levels(caplog)


@override_settings(STRIPE_SHOP_NAME=SHOP, STRIPE_SECRET_KEY="sk_test")
@pytest.mark.parametrize("payment_intent_id", [None, "pi_test"], ids=["no intent", "unpaid intent"])
def test_call_without_a_payment_is_only_a_warning(cart_client, mocker, caplog, payment_intent_id):
    """Nobody was charged, so no alarm: a forged call must not wake anybody up."""
    create_order(cart_client, mocker, intent(status="requires_payment_method"), payment_intent_id=payment_intent_id)

    assert levels(caplog) == {"WARNING"}
