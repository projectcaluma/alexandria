import pytest

from alexandria.esign import pdf
from alexandria.esign.tests.helpers import sign_pdf, timestamp_pdf


@pytest.mark.parametrize("add_signature", [sign_pdf, timestamp_pdf])
def test_last_signature(pdf_content, add_signature):
    # The last of several signatures
    content = add_signature(sign_pdf(pdf_content))

    embedded = pdf.last_signature(content)

    assert embedded.signer_name == "Winston Smith"
    assert embedded.signed_at is not None
