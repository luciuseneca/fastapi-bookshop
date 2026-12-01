import pytest

from app.user.api.requests.customer.login import CustomerLoginREQT
from app.user.api.requests.customer.register import CustomerRegisterREQT
from app.user.exception.customer.invalid_creds import CustomerInvalidEmailERR


def test_registration_normalizes_email_case():
    request = CustomerRegisterREQT(
        email="Book.Reader@EXAMPLE.ORG", username="reader", password="Example1!",
    )

    assert request.email == "book.reader@example.org"


@pytest.mark.parametrize(
    "email",
    ["reader", "reader@", "reader@example", "reader..book@example.org", "\u0130stanbul@example.org"],
)
def test_registration_rejects_invalid_or_unsupported_email(email):
    with pytest.raises(CustomerInvalidEmailERR):
        CustomerRegisterREQT(email=email, username="reader", password="Example1!")


def test_login_passes_legacy_unicode_email_to_database_without_case_conversion():
    email = "\u0130stanbul@example.org"
    request = CustomerLoginREQT(email=email, password="Example1!")

    assert request.email == email
