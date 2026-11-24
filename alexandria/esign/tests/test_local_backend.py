from io import BytesIO

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from pyhanko.pdf_utils.reader import PdfFileReader
from rest_framework.exceptions import ValidationError

from alexandria.esign.backends.local import LocalBackend
from alexandria.esign.dev import example_stamp_data
from alexandria.esign.models import Signature, SignatureRequest
from alexandria.esign.tests.helpers import data_file


@pytest.fixture(autouse=True)
def debug(settings):
    # The local backend requires DEBUG
    settings.DEBUG = True


def test_requires_debug(settings):
    settings.DEBUG = False

    with pytest.raises(ImproperlyConfigured):
        LocalBackend()


@pytest.mark.django_db
def test_sign(pdf_file, signature_request_factory):
    signature_request = signature_request_factory(
        source_file=pdf_file, created_by_user="admin", created_by_group="admin"
    )
    backend = LocalBackend()

    assert backend.is_enabled_for("admin")
    backend.request_signature(signature_request)
    assert signature_request.status == SignatureRequest.Status.REQUESTED
    backend.poll_signature(signature_request)

    assert signature_request.status == SignatureRequest.Status.DONE
    signature = Signature.objects.get()
    assert signature.signer_name == "Alexandria Development"
    assert signature.signature_type == Signature.Type.ADVANCED


@pytest.mark.django_db
def test_fetch_final_state(pdf_file, signature_request_factory):
    signature_request = signature_request_factory(source_file=pdf_file)
    backend = LocalBackend()
    backend.request_signature(signature_request)

    backend.fetch_final_state(signature_request)

    assert signature_request.status == SignatureRequest.Status.TIMEOUT
    assert signature_request.prepared_content is None


@pytest.mark.django_db
@pytest.mark.parametrize("visible", [True, False])
def test_stamp(pdf_file, signature_request_factory, visible):
    data = example_stamp_data(pdf_file, "admin", "admin") if visible else {}
    signature_request = signature_request_factory(
        source_file=pdf_file, kind=SignatureRequest.Kind.STAMP
    )

    LocalBackend().stamp(signature_request, data=data)

    assert signature_request.status == SignatureRequest.Status.DONE
    assert signature_request.signature_type == SignatureRequest.Type.TIMESTAMP
    result = signature_request.signatures.get()
    assert result.kind == Signature.Kind.STAMP
    stamp = PdfFileReader(
        BytesIO(result.signed_file.content.read())
    ).embedded_signatures[-1]
    assert stamp.sig_object_type == "/DocTimeStamp"
    assert any(float(v) for v in stamp.sig_field["/Rect"]) is visible


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["signature", "stamp"])
def test_unsignable_pdf(file_factory, signature_request_factory, kind):
    # Signed with `pdf_hash_sign`, like DeepSign
    file = file_factory(
        mime_type="application/pdf",
        content=ContentFile(
            data_file("pyhanko/minimal-hybrid-xref.pdf"), name="hybrid.pdf"
        ),
    )
    signature_request = signature_request_factory(source_file=file, kind=kind)
    backend = LocalBackend()

    with pytest.raises(ValidationError, match="outdated format"):
        if kind == "stamp":
            backend.stamp(signature_request, data={})
        else:
            backend.request_signature(signature_request)
