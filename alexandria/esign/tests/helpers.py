"""Helpers for the esign tests."""

import datetime
from functools import cache
from io import BytesIO

from asgiref.sync import async_to_sync
from asn1crypto import keys, x509
from cryptography import x509 as crypto_x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.urls import reverse
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers
from pyhanko.sign.signers.pdf_cms import SimpleSigner
from pyhanko.sign.timestamps.dummy_client import DummyTimeStamper
from pyhanko_certvalidator.registry import SimpleCertificateStore

from alexandria.esign import pdf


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
