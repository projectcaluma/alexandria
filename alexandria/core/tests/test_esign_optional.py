import pytest
from django.urls import reverse
from rest_framework.status import HTTP_200_OK


@pytest.fixture
def esign_not_installed(mocker):
    """Hosts can leave out the optional `alexandria.esign` app."""
    for module in ["serializers", "views"]:
        mocker.patch(f"alexandria.core.{module}.esign_installed", return_value=False)


@pytest.mark.django_db
def test_documents_without_esign(
    admin_client, esign_not_installed, file_factory, signature_factory
):
    file = file_factory(mime_type="application/pdf")
    # Not shown without the app
    signature_factory(signed_file=file)

    detail = admin_client.get(reverse("document-detail", args=[file.document.pk]))
    files = admin_client.get(reverse("file-list"), {"include": "document"})

    assert detail.status_code == HTTP_200_OK
    assert files.status_code == HTTP_200_OK
    for attributes in [
        detail.json()["data"]["attributes"],
        files.json()["included"][0]["attributes"],
    ]:
        assert attributes["can-sign"] is False
        assert attributes["can-stamp"] is False
        assert attributes["is-signed"] is False
        assert attributes["is-stamped"] is False
