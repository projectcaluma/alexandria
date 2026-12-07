from abc import ABC, abstractmethod
from datetime import timedelta
from typing import TYPE_CHECKING

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException

if TYPE_CHECKING:  # pragma: no cover
    from alexandria.esign.models import SignatureRequest


class SignatureProviderError(APIException):
    """The signature provider failed or returned an unexpected response."""

    status_code = 502
    default_detail = _("The signature provider is not available.")
    default_code = "signature_provider_error"


class SignatureBackend(ABC):
    """Contract for signature provider implementations.

    One backend is configured per deployment via `ALEXANDRIA_ESIGN_BACKEND`.

    `request_signature`, `poll_signature` and `fetch_final_state` update the
    given request in place (`signature_type`, `status`,
    `provider_reference`, `provider_status`, `action_url`, `provider_data`,
    `prepared_content`, `timeout`). The caller saves it.

    Backends where the user signs in an external tool set `action_url` in
    `request_signature`. The frontend opens it and keeps polling until the request is
    no longer active.
    """

    # MIME types of original files this backend can sign and stamp. The default
    # fits backends embedding the signature into the PDF themselves (PAdES).
    signable_mime_types: tuple[str, ...] = ("application/pdf",)

    @abstractmethod
    def is_enabled_for(self, group: str | None) -> bool:
        """Return whether members of `group` are allowed to sign."""
        ...  # pragma: no cover

    @abstractmethod
    def request_signature(self, signature_request: "SignatureRequest") -> None:
        """Start the signature process at the provider."""
        ...  # pragma: no cover

    @abstractmethod
    def poll_signature(self, signature_request: "SignatureRequest") -> None:
        """Fetch the current state from the provider.

        Once the provider returns the signature, the backend stores the signed
        file as new version with `alexandria.esign.api.store_signed_file`,
        which creates the `Signature` and sets the status to `done`.
        """
        ...  # pragma: no cover

    # How long `fetch_final_state` is retried after the timeout while the
    # provider is not available
    final_check_max_age: timedelta

    @abstractmethod
    def fetch_final_state(self, signature_request: "SignatureRequest") -> None:
        """Finish a request that ran into its timeout (status `expired`).

        The user may have confirmed in the meantime: store the signature like
        `poll_signature` does. Otherwise set the final status, e.g. `timeout`.
        Raise `SignatureProviderError` if the provider is not available, it is
        retried until `final_check_max_age` after the timeout.
        """
        ...  # pragma: no cover

    @abstractmethod
    def stamp(self, signature_request: "SignatureRequest", data: dict) -> None:
        """Stamp `signature_request.source_file`, e.g. with a timestamp or a seal.

        Stamps need no confirmation, so this runs synchronously: set
        `signature_type` and store the stamped file as new version of the
        document with `alexandria.esign.api.store_signed_file`, passing the
        request. That creates the `Signature` and finishes the request.

        `data` is backend specific, e.g. the visible stamp image.
        """
        ...  # pragma: no cover
