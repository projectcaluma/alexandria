"""Helpers for the esign tests."""

import datetime
from functools import cache
from io import BytesIO
from pathlib import Path

from asgiref.sync import async_to_sync
from asn1crypto import keys, x509
from cryptography import x509 as crypto_x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.urls import reverse
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.pdf_utils.writer import copy_into_new_writer
from pyhanko.sign import signers
from pyhanko.sign.signers.pdf_cms import SimpleSigner
from pyhanko.sign.timestamps.dummy_client import DummyTimeStamper
from pyhanko_certvalidator.registry import SimpleCertificateStore

from alexandria.esign import pdf, pdf_hash_sign


@cache
def signer() -> SimpleSigner:
    """Self-signed signer standing in for the signature provider.

    Cached, generating the key is slow.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = crypto_x509.Name(
        [crypto_x509.NameAttribute(NameOID.COMMON_NAME, "Winston Smith")]
    )
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        crypto_x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(crypto_x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    signing_cert = x509.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    return SimpleSigner(
        signing_cert=signing_cert,
        signing_key=keys.PrivateKeyInfo.load(
            key.private_bytes(
                serialization.Encoding.DER,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        ),
        cert_registry=SimpleCertificateStore.from_certs([signing_cert]),
    )


def _timestamper() -> DummyTimeStamper:
    return DummyTimeStamper(
        tsa_cert=signer().signing_cert,
        tsa_key=signer().signing_key,
        certs_to_embed=SimpleCertificateStore.from_certs([signer().signing_cert]),
    )


def sign_pdf(content: bytes) -> bytes:
    """Return the PDF with a signature of `signer`."""
    writer = IncrementalPdfFileWriter(BytesIO(content))
    output = async_to_sync(signers.async_sign_pdf)(
        writer,
        signers.PdfSignatureMetadata(
            field_name=pdf.new_field_name(writer.prev), md_algorithm="sha256"
        ),
        signer=signer(),
    )
    return output.getvalue()


def timestamp_pdf(content: bytes) -> bytes:
    """Return the PDF with a document timestamp of `signer`."""
    writer = IncrementalPdfFileWriter(BytesIO(content))
    stamper = signers.PdfTimeStamper(
        timestamper=_timestamper(), field_name=pdf.new_field_name(writer.prev)
    )
    output = async_to_sync(stamper.async_timestamp_pdf)(writer, "sha256")
    return output.getvalue()


def sign_digest(document_digest: bytes) -> bytes:
    """Return the DER encoded CMS signature for a document digest."""
    return async_to_sync(signer().async_sign)(
        data_digest=document_digest,
        digest_algorithm=pdf_hash_sign.DIGEST_ALGORITHM,
        use_pades=True,
    ).dump()


def timestamp_token(document_digest: bytes) -> bytes:
    """Return a DER encoded RFC 3161 timestamp token for a document digest."""
    return async_to_sync(_timestamper().async_timestamp)(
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
                    "file": {"data": {"type": "files", "id": str(file.pk)}}
                },
            }
        },
    )
