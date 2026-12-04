"""/stripe/create-payment-intent/ checks the checkout form like check and pay does, before Stripe is asked for a
payment: the shop's checkout form (``LFS_ONE_PAGE_CHECKOUT_FORM``) and, if the shop asks for it, the confirmation of
the terms. A refused form gets no PaymentIntent, so the card cannot be charged.

Stripe is the boundary: ``stripe.PaymentIntent.create`` is replaced by what Stripe would answer.
"""

import json

import pytest
from django.urls import reverse

from lfs.core.models import Shop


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
