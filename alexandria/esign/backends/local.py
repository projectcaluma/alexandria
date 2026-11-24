"""Local signature provider for development and the tests.

Signs and timestamps with a self-signed certificate created at runtime, so
validators report the signatures as untrusted. A signature completes on the
first poll, without confirmation. Only allowed with `DEBUG`.

The tests use `sign_pdf` and `timestamp_pdf` as stand-in for a provider.
"""

import datetime
from functools import cache
from io import BytesIO

from asgiref.sync import async_to_sync
from asn1crypto import keys, x509
from cryptography import x509 as crypto_x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers
from pyhanko.sign.fields import SigSeedSubFilter
from pyhanko.sign.signers.pdf_cms import SimpleSigner
from pyhanko.sign.timestamps.dummy_client import DummyTimeStamper
from pyhanko_certvalidator.registry import SimpleCertificateStore

from alexandria.esign import pdf, pdf_hash_sign
from alexandria.esign.api import store_signed_file
from alexandria.esign.models import SignatureRequest

from .base import SignatureBackend

SIGNER_NAME = "Alexandria Development"
# Space reserved in the PDF for the signature, the local signature contains
# no revocation info
BYTES_RESERVED = 16384


@cache
def signer() -> SimpleSigner:
    """Return a signer with a self-signed certificate.

    Cached, one per process: generating the key is slow.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = crypto_x509.Name(
        [crypto_x509.NameAttribute(NameOID.COMMON_NAME, SIGNER_NAME)]
    )
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        crypto_x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(crypto_x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        # Also used as timestamp authority
        .add_extension(
            crypto_x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]),
            critical=True,
        )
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


def timestamper() -> DummyTimeStamper:
    """Return a timestamp authority with the certificate of `signer`."""
    return DummyTimeStamper(
        tsa_cert=signer().signing_cert,
        tsa_key=signer().signing_key,
        certs_to_embed=SimpleCertificateStore.from_certs([signer().signing_cert]),
    )


def sign_pdf(content: bytes) -> bytes:
    """Return the PDF with a PAdES signature of `signer`."""
    writer = IncrementalPdfFileWriter(BytesIO(content))
    output = async_to_sync(signers.async_sign_pdf)(
        writer,
        signers.PdfSignatureMetadata(
            field_name=pdf.new_field_name(writer.prev),
            md_algorithm=pdf_hash_sign.DIGEST_ALGORITHM,
            subfilter=SigSeedSubFilter.PADES,
        ),
        signer=signer(),
    )
    return output.getvalue()


def timestamp_pdf(content: bytes) -> bytes:
    """Return the PDF with an invisible document timestamp of `signer`."""
    writer = IncrementalPdfFileWriter(BytesIO(content))
    stamper = signers.PdfTimeStamper(
        timestamper=timestamper(), field_name=pdf.new_field_name(writer.prev)
    )
    output = async_to_sync(stamper.async_timestamp_pdf)(
        writer, pdf_hash_sign.DIGEST_ALGORITHM
    )
    return output.getvalue()


class LocalBackend(SignatureBackend):
    """Development provider, enabled for every group.

    Signs like a remote provider: the PDF is prepared with `pdf_hash_sign`
    and only the digest is signed.
    """

    final_check_max_age = datetime.timedelta(minutes=10)

    def __init__(self):
        if not settings.DEBUG:
            raise ImproperlyConfigured(
                "The local signature backend can only be used in DEBUG mode!"
            )

    def is_enabled_for(self, group):
        return bool(group)

    def request_signature(self, signature_request):
        signature_request.signature_type = SignatureRequest.Type.ADVANCED
        with signature_request.source_file.content.open() as content:
            try:
                prepared = pdf_hash_sign.prepare(
                    content.read(), bytes_reserved=BYTES_RESERVED
                )
            except pdf_hash_sign.UnsignablePdfError as e:
                raise pdf_hash_sign.validation_error(e) from e

        signature_request.status = SignatureRequest.Status.REQUESTED
        signature_request.provider_data = {
            "digest": pdf_hash_sign.serialize_digest(prepared.digest)
        }
        signature_request.prepared_content = prepared.content
        signature_request.timeout = timezone.now() + datetime.timedelta(minutes=2)

    def poll_signature(self, signature_request):
        # Confirmed right away
        digest = pdf_hash_sign.deserialize_digest(
            signature_request.provider_data["digest"]
        )
        signature = async_to_sync(signer().async_sign)(
            data_digest=digest.document_digest,
            digest_algorithm=pdf_hash_sign.DIGEST_ALGORITHM,
            use_pades=True,
        ).dump()
        store_signed_file(
            signature_request.source_file,
            content=pdf_hash_sign.finish(
                signature_request.prepared_content, digest, signature
            ),
            signature=signature,
            signature_type=signature_request.signature_type,
            user=signature_request.created_by_user,
            group=signature_request.created_by_group,
            signature_request=signature_request,
        )

    def fetch_final_state(self, signature_request):
        # Confirmed on the first poll, an expired request was never polled
        signature_request.status = SignatureRequest.Status.TIMEOUT
        signature_request.prepared_content = None

    def stamp(self, signature_request, data):
        """Timestamp locally, with the visible stamp if `data` contains one."""
        signature_request.signature_type = SignatureRequest.Type.TIMESTAMP
        tsa = timestamper()
        tokens = []

        def request_token(digest: bytes) -> bytes:
            tokens.append(
                async_to_sync(tsa.async_timestamp)(
                    digest, pdf_hash_sign.DIGEST_ALGORITHM
                ).dump()
            )
            return tokens[-1]

        appearance = None
        if data.get("image") or data.get("text"):
            appearance = pdf_hash_sign.StampAppearance(
                box=pdf_hash_sign.DEFAULT_STAMP_BOX,
                image=data.get("image"),
                text=data.get("text"),
            )

        file = signature_request.source_file
        with file.content.open() as content:
            try:
                stamped = pdf_hash_sign.timestamp(
                    content.read(),
                    bytes_reserved=BYTES_RESERVED,
                    request_token=request_token,
                    appearance=appearance,
                )
            except pdf_hash_sign.UnsignablePdfError as e:
                raise pdf_hash_sign.validation_error(e) from e

        store_signed_file(
            file,
            content=stamped,
            signature=tokens[-1],
            signature_type=signature_request.signature_type,
            user=signature_request.created_by_user,
            group=signature_request.created_by_group,
            signature_request=signature_request,
        )
