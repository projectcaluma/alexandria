import os

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from generic_permissions.config import ObjectPermissionsConfig
from generic_permissions.permissions import object_permission_for
from rest_framework.status import HTTP_200_OK, HTTP_403_FORBIDDEN

from alexandria.core.models import Document
from alexandria.esign import api
from alexandria.esign.backends.local import sign_pdf, timestamp_pdf
from alexandria.esign.models import Signature, SignatureRequest


def upload(file_factory, document, pdf_content):
    """Add a version not created by signing (upload, replace, WebDAV)."""
    return file_factory(
        document=document,
        mime_type="application/pdf",
        content=ContentFile(pdf_content, name="document.pdf"),
    )


def sign(signature_request_factory, file, kind=SignatureRequest.Kind.SIGNATURE):
    """Sign or stamp `file` like a backend, return the created signature."""
    signature_request = signature_request_factory(
        source_file=file,
        kind=kind,
        created_by_user="admin",
        created_by_group="admin",
    )
    with file.content.open() as content:
        signed = (timestamp_pdf if kind == SignatureRequest.Kind.STAMP else sign_pdf)(
            content.read()
        )
    signature = api.store_signed_file(
        file,
        content=signed,
        signature=os.urandom(16),
        signature_type=(
            Signature.Type.TIMESTAMP
            if kind == SignatureRequest.Kind.STAMP
            else Signature.Type.QUALIFIED
        ),
        user="admin",
        group="admin",
        signature_request=signature_request,
    )
    signature_request.save()
    return signature


def current(document):
    return set(api.current_signatures(document))


def document_attributes(client, document):
    response = client.get(reverse("document-detail", args=[document.pk]))
    assert response.status_code == HTTP_200_OK
    return response.json()["data"]["attributes"]


def current_flags(client, document):
    """`is-current` of the signatures by id."""
    response = client.get(
        reverse("signature-list"), {"filter[document]": str(document.pk)}
    )
    assert response.status_code == HTTP_200_OK
    return {r["id"]: r["attributes"]["is-current"] for r in response.json()["data"]}


@pytest.mark.django_db
def test_sign_and_stamp(
    admin_client, document_factory, file_factory, signature_request_factory, pdf_content
):
    document = document_factory()
    original = upload(file_factory, document, pdf_content)

    signature = sign(signature_request_factory, original)
    stamp = sign(
        signature_request_factory,
        signature.signed_file,
        kind=SignatureRequest.Kind.STAMP,
    )

    # Stamping appends, the signature stays part of the latest version
    assert current(document) == {signature, stamp}
    attributes = document_attributes(admin_client, document)
    assert attributes["is-signed"] is True
    assert attributes["is-stamped"] is True
    assert current_flags(admin_client, document) == {
        str(signature.pk): True,
        str(stamp.pk): True,
    }


@pytest.mark.django_db
def test_new_version_invalidates(
    admin_client, document_factory, file_factory, signature_request_factory, pdf_content
):
    document = document_factory()
    signature = sign(
        signature_request_factory, upload(file_factory, document, pdf_content)
    )

    # e.g. replaced or edited via WebDAV
    upload(file_factory, document, pdf_content)

    assert current(document) == set()
    attributes = document_attributes(admin_client, document)
    assert attributes["is-signed"] is False
    assert attributes["is-stamped"] is False
    assert current_flags(admin_client, document) == {str(signature.pk): False}


@pytest.mark.django_db
def test_signed_again_after_new_version(
    admin_client, document_factory, file_factory, signature_request_factory, pdf_content
):
    document = document_factory()
    first = sign(signature_request_factory, upload(file_factory, document, pdf_content))
    replaced = upload(file_factory, document, pdf_content)

    second = sign(signature_request_factory, replaced)

    # The replaced version contained no signature
    assert current(document) == {second}
    assert current_flags(admin_client, document) == {
        str(first.pk): False,
        str(second.pk): True,
    }


@pytest.mark.django_db
def test_deleted_version(
    admin_client, document_factory, file_factory, signature_request_factory, pdf_content
):
    """Validity is recorded with the signed version, not taken from the order.

    a (upload) -> b (signed) -> c (replaced) -> d (c signed), then c is
    deleted: the signature of b is not part of d.
    """
    document = document_factory()
    first = sign(signature_request_factory, upload(file_factory, document, pdf_content))
    replaced = upload(file_factory, document, pdf_content)
    second = sign(signature_request_factory, replaced)

    replaced.delete()

    assert current(document) == {second}
    assert current_flags(admin_client, document) == {
        str(first.pk): False,
        str(second.pk): True,
    }


@pytest.mark.django_db
def test_deleted_latest_version(
    document_factory, file_factory, signature_request_factory, pdf_content
):
    document = document_factory()
    first = sign(signature_request_factory, upload(file_factory, document, pdf_content))
    replaced = upload(file_factory, document, pdf_content)
    second = sign(signature_request_factory, replaced)

    second.signed_file.delete()
    replaced.delete()

    # The signed version of the first signature is the latest again
    assert current(document) == {first}


@pytest.mark.django_db
def test_signer_name_and_files(
    admin_client, document_factory, file_factory, signature_request_factory, pdf_content
):
    document = document_factory()
    original = upload(file_factory, document, pdf_content)
    signature = sign(signature_request_factory, original)

    response = admin_client.get(
        reverse("signature-list"),
        {"filter[document]": str(document.pk), "include": "signature-request"},
    )

    data = response.json()
    attributes = data["data"][0]["attributes"]
    relationships = data["data"][0]["relationships"]
    assert attributes["signer-name"] == signature.signer_name
    # The version created by the signature, the request was made on the previous
    assert relationships["signed-file"]["data"]["id"] == str(signature.signed_file.pk)
    request = data["included"][0]
    assert request["relationships"]["source-file"]["data"]["id"] == str(original.pk)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kind,signature_type,is_signed,is_stamped",
    [
        # e.g. a provider creating qualified seals
        (SignatureRequest.Kind.STAMP, Signature.Type.QUALIFIED, False, True),
        (SignatureRequest.Kind.SIGNATURE, Signature.Type.TIMESTAMP, True, False),
    ],
)
def test_kind_independent_of_type(
    admin_client,
    document_factory,
    file_factory,
    signature_request_factory,
    pdf_content,
    kind,
    signature_type,
    is_signed,
    is_stamped,
):
    document = document_factory()
    signature = sign(
        signature_request_factory,
        upload(file_factory, document, pdf_content),
        kind=kind,
    )
    Signature.objects.filter(pk=signature.pk).update(signature_type=signature_type)

    attributes = document_attributes(admin_client, document)

    assert attributes["is-signed"] is is_signed
    assert attributes["is-stamped"] is is_stamped


class DenyAction:
    denied = ""

    @object_permission_for(Document)
    def has_object_permission_for_document(self, request, instance, action=None):
        return action != self.denied


@pytest.mark.django_db
@pytest.mark.parametrize(
    "denied,kind",
    [("sign", "signature"), ("stamp", "stamp")],
)
def test_document_permission(
    admin_client, file_factory, reset_config_classes, denied, kind
):
    DenyAction.denied = denied
    ObjectPermissionsConfig.register_handler_class(DenyAction)
    file = file_factory(mime_type="application/pdf")

    response = admin_client.post(
        reverse("signaturerequest-list"),
        {
            "data": {
                "type": "signature-requests",
                "attributes": {"kind": kind},
                "relationships": {
                    "source-file": {"data": {"type": "files", "id": str(file.pk)}}
                },
            }
        },
    )

    assert response.status_code == HTTP_403_FORBIDDEN
    # Independent of each other
    attributes = document_attributes(admin_client, file.document)
    assert attributes["can-sign"] is (denied != "sign")
    assert attributes["can-stamp"] is (denied != "stamp")
