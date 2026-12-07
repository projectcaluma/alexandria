import pytest
from django.urls import reverse
from generic_permissions.config import VisibilitiesConfig
from generic_permissions.visibilities import filter_queryset_for
from rest_framework.status import HTTP_200_OK, HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND

from alexandria.core.models import File
from alexandria.esign.models import SignatureRequest
from alexandria.esign.tests.helpers import create_signature_request


class HideFile:
    """Host visibility hiding one file."""

    hidden = None

    @filter_queryset_for(File)
    def filter_queryset_for_file(self, queryset, request):
        return queryset.exclude(pk=self.hidden)


@pytest.fixture
def hidden_file(file_factory, reset_config_classes):
    file = file_factory(mime_type="application/pdf")
    HideFile.hidden = file.pk
    VisibilitiesConfig.register_handler_class(HideFile)
    return file


@pytest.mark.django_db
@pytest.mark.parametrize(
    "created_by_user,created_by_group,visible",
    [
        ("admin", "admin", True),
        ("someone-else", "admin", False),
        # Same user acting for another organisation
        ("admin", "other", False),
    ],
)
def test_only_own_signature_requests(
    admin_client, signature_request_factory, created_by_user, created_by_group, visible
):
    signature_request = signature_request_factory(
        created_by_user=created_by_user, created_by_group=created_by_group
    )

    listed = admin_client.get(reverse("signaturerequest-list"))
    detail = admin_client.get(
        reverse("signaturerequest-detail", args=[signature_request.pk])
    )

    assert [r["id"] for r in listed.json()["data"]] == (
        [str(signature_request.pk)] if visible else []
    )
    assert detail.status_code == (HTTP_200_OK if visible else HTTP_404_NOT_FOUND)


@pytest.mark.django_db
def test_signatures_visible_with_file(admin_client, signature_factory, hidden_file):
    visible = signature_factory()
    signature_factory(signed_file=hidden_file)

    response = admin_client.get(reverse("signature-list"))

    assert [s["id"] for s in response.json()["data"]] == [str(visible.pk)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "created_by_user,own", [("admin", True), ("someone-else", False)]
)
def test_signature_relationships(
    admin_client, signature_factory, signature_request_factory, created_by_user, own
):
    signature_request = signature_request_factory(
        created_by_user=created_by_user, created_by_group="admin"
    )
    signature = signature_factory(signature_request=signature_request)

    response = admin_client.get(
        reverse("signature-detail", args=[signature.pk]),
        {"include": "signature-request"},
    )

    assert response.status_code == HTTP_200_OK
    data = response.json()
    relationships = data["data"]["relationships"]
    # The frontend shows the signature at the version it created
    assert relationships["signed-file"]["data"]["id"] == str(signature.signed_file.pk)
    # Only the own request is visible
    if own:
        assert relationships["signature-request"]["data"]["id"] == str(
            signature_request.pk
        )
        assert [i["id"] for i in data["included"]] == [str(signature_request.pk)]
    else:
        assert relationships["signature-request"]["data"] is None
        assert data.get("included", []) == []


@pytest.mark.django_db
def test_create_on_invisible_file(admin_client, hidden_file):
    response = create_signature_request(admin_client, hidden_file)

    assert response.status_code == HTTP_400_BAD_REQUEST
    assert not SignatureRequest.objects.exists()
