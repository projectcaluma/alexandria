import pytest
from django.urls import reverse
from generic_permissions.config import ObjectPermissionsConfig
from generic_permissions.permissions import object_permission_for
from rest_framework.status import HTTP_200_OK, HTTP_403_FORBIDDEN

from alexandria.core.models import Document
from alexandria.esign import api
from alexandria.esign.models import Signature, SignatureRequest


@pytest.fixture
def signed_document(document_factory, file_factory, signature_request_factory):
    """Upload, QES signature, then stamp: every version still current."""
    document = document_factory()
    upload = file_factory(document=document, mime_type="application/pdf")
    sign_request = signature_request_factory(
        file=upload,
        status=SignatureRequest.Status.DONE,
        signature_type=SignatureRequest.Type.QUALIFIED,
    )
    signed = file_factory(document=document, mime_type="application/pdf")
    Signature.objects.create(
        file=signed,
        signature_request=sign_request,
        signature_type=Signature.Type.QUALIFIED,
        signer_name="Winston Smith",
        signed_at=signed.created_at,
        signature_hash="hash",
    )
    stamp_request = signature_request_factory(
        file=signed,
        status=SignatureRequest.Status.DONE,
        kind=SignatureRequest.Kind.STAMP,
        signature_type=SignatureRequest.Type.TIMESTAMP,
    )
    stamped = file_factory(document=document, mime_type="application/pdf")
    Signature.objects.create(
        file=stamped,
        signature_request=stamp_request,
        kind=Signature.Kind.STAMP,
        signature_type=Signature.Type.TIMESTAMP,
        signer_name="TSA",
        signed_at=stamped.created_at,
        signature_hash="hash",
    )
    return document


def _document_attributes(client, document):
    response = client.get(reverse("document-detail", args=[document.pk]))
    assert response.status_code == HTTP_200_OK
    return response.json()["data"]["attributes"]


def _current_flags(client, document):
    """`is-current` of the signature requests and signatures by type."""
    flags = {}
    for url_name in ["signaturerequest-list", "signature-list"]:
        response = client.get(reverse(url_name), {"filter[document]": str(document.pk)})
        assert response.status_code == HTTP_200_OK
        flags[url_name] = {
            r["attributes"]["signature-type"]: r["attributes"]["is-current"]
            for r in response.json()["data"]
        }
    return flags


@pytest.mark.django_db
@pytest.mark.parametrize("new_version", [False, True])
def test_signatures_current(admin_client, signed_document, file_factory, new_version):
    if new_version:
        # e.g. replaced or edited via WebDAV, invalidates the signatures
        file_factory(document=signed_document, mime_type="application/pdf")
    current = not new_version

    assert len(api.current_files(signed_document)) == (3 if current else 1)
    attributes = _document_attributes(admin_client, signed_document)
    assert attributes["is-signed"] is current
    assert attributes["is-stamped"] is current
    flags = {"qualified": current, "timestamp": current}
    assert _current_flags(admin_client, signed_document) == {
        "signaturerequest-list": flags,
        "signature-list": flags,
    }


@pytest.mark.django_db
def test_signer_name_and_signed_file(admin_client, signed_document):
    response = admin_client.get(
        reverse("signaturerequest-list"),
        {
            "filter[document]": str(signed_document.pk),
            "filter[signature_type]": "qualified",
        },
    )

    data = response.json()["data"][0]
    signature = Signature.objects.get(signature_type=Signature.Type.QUALIFIED)
    assert data["attributes"]["signer-name"] == "Winston Smith"
    # The version created by the signature, the request was made on the previous
    assert data["relationships"]["signed-file"]["data"]["id"] == str(signature.file.pk)
    assert data["relationships"]["file"]["data"]["id"] != str(signature.file.pk)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kind,signature_type,is_signed,is_stamped",
    [
        # e.g. a provider creating qualified seals
        (Signature.Kind.STAMP, Signature.Type.QUALIFIED, False, True),
        (Signature.Kind.SIGNATURE, Signature.Type.TIMESTAMP, True, False),
    ],
)
def test_kind_independent_of_type(
    admin_client, signature_factory, kind, signature_type, is_signed, is_stamped
):
    signature = signature_factory(kind=kind, signature_type=signature_type)

    attributes = _document_attributes(admin_client, signature.file.document)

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
                    "file": {"data": {"type": "files", "id": str(file.pk)}}
                },
            }
        },
    )

    assert response.status_code == HTTP_403_FORBIDDEN
    assert _document_attributes(admin_client, file.document)["can-sign"] is (
        denied != "sign"
    )
