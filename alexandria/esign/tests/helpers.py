"""Helpers for the esign tests."""

from io import BytesIO
from pathlib import Path

from asgiref.sync import async_to_sync
from django.urls import reverse
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.pdf_utils.writer import copy_into_new_writer

from alexandria.esign import pdf_hash_sign
from alexandria.esign.backends.local import signer, timestamper


def sign_digest(document_digest: bytes) -> bytes:
    """Return the DER encoded CMS signature for a document digest."""
    return async_to_sync(signer().async_sign)(
        data_digest=document_digest,
        digest_algorithm=pdf_hash_sign.DIGEST_ALGORITHM,
        use_pades=True,
    ).dump()


def timestamp_token(document_digest: bytes) -> bytes:
    """Return a DER encoded RFC 3161 timestamp token for a document digest."""
    return async_to_sync(timestamper().async_timestamp)(
        document_digest, pdf_hash_sign.DIGEST_ALGORITHM
    ).dump()


def data_file(name: str) -> bytes:
    """Return the content of a file in `esign/tests/data`."""
    return (Path(__file__).parent / "data" / name).read_bytes()


def encrypted_pdf(content: bytes) -> bytes:
    """Return the PDF encrypted with an owner password only.

    It opens without a password, but has permission restrictions.
    """
    writer = copy_into_new_writer(PdfFileReader(BytesIO(content)))
    writer.encrypt(owner_pass=b"owner", user_pass=b"")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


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
