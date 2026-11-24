"""Local signature provider for development.

Signs and timestamps with a self-signed certificate created at runtime, so
validators report the signatures as untrusted. A signature completes on the
first poll, without confirmation. Only allowed with `DEBUG`.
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
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign import signers
from pyhanko.sign.fields import SigSeedSubFilter
from pyhanko.sign.signers.pdf_cms import SimpleSigner
from pyhanko.sign.timestamps.dummy_client import DummyTimeStamper
from pyhanko_certvalidator.registry import SimpleCertificateStore

from alexandria.esign import pdf
from alexandria.esign.api import store_signed_file
from alexandria.esign.models import SignatureRequest

from .base import SignatureBackend

DIGEST_ALGORITHM = "sha256"


@cache
def _signer() -> SimpleSigner:
    """Return a signer with a self-signed certificate, one per process."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = crypto_x509.Name(
        [crypto_x509.NameAttribute(NameOID.COMMON_NAME, "Alexandria Development")]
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


class LocalBackend(SignatureBackend):
    """Development provider, enabled for every group."""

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
        signature_request.status = SignatureRequest.Status.REQUESTED
        signature_request.timeout = timezone.now() + datetime.timedelta(minutes=2)

    def poll_signature(self, signature_request):
        # Confirmed right away
        writer = self._writer(signature_request.file)
        output = async_to_sync(signers.async_sign_pdf)(
            writer,
            signers.PdfSignatureMetadata(
                field_name=pdf.new_field_name(writer.prev),
                md_algorithm=DIGEST_ALGORITHM,
                subfilter=SigSeedSubFilter.PADES,
            ),
            signer=_signer(),
        )
        self._store(signature_request, output.getvalue())

    def fetch_final_state(self, signature_request):
        # Confirmed on the first poll, an expired request was never polled
        signature_request.status = SignatureRequest.Status.TIMEOUT
        signature_request.prepared_content = None

    def stamp(self, signature_request, data):
        """Add an invisible document timestamp, `data` is ignored."""
        signature_request.signature_type = SignatureRequest.Type.TIMESTAMP
        signer = _signer()
        timestamper = DummyTimeStamper(
            tsa_cert=signer.signing_cert,
            tsa_key=signer.signing_key,
            certs_to_embed=SimpleCertificateStore.from_certs([signer.signing_cert]),
        )
        writer = self._writer(signature_request.file)
        stamper = signers.PdfTimeStamper(
            timestamper=timestamper, field_name=pdf.new_field_name(writer.prev)
        )
        output = async_to_sync(stamper.async_timestamp_pdf)(writer, DIGEST_ALGORITHM)
        self._store(signature_request, output.getvalue())

    def _writer(self, file):
        with file.content.open() as content:
            return IncrementalPdfFileWriter(BytesIO(content.read()))

    def _store(self, signature_request, content):
        signature = PdfFileReader(BytesIO(content)).embedded_signatures[-1]
        store_signed_file(
            signature_request.file,
            content=content,
            signature=signature.pkcs7_content,
            signature_type=signature_request.signature_type,
            user=signature_request.created_by_user,
            group=signature_request.created_by_group,
            signature_request=signature_request,
        )
