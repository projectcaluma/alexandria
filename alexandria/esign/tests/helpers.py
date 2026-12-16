"""Helpers for the esign tests."""

from django.urls import reverse


def create_signature_request(client, file, kind="signature", **attributes):
    """Start signing or stamping `file` through the API."""
    return client.post(
        reverse("signaturerequest-list"),
        {
            "data": {
                "type": "signature-requests",
                "attributes": {"kind": kind, **attributes},
                "relationships": {
                    "source-file": {"data": {"type": "files", "id": str(file.pk)}}
                },
            }
        },
    )
