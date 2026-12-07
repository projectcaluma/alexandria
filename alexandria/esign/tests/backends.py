from datetime import timedelta

from django.utils import timezone

from alexandria.esign.backends.base import SignatureBackend
from alexandria.esign.models import Signature, SignatureRequest


class FakeBackend(SignatureBackend):
    enabled_groups = {"admin"}
    stamp_type = Signature.Type.TIMESTAMP
    final_check_max_age = timedelta(minutes=10)

    def is_enabled_for(self, group):
        return group in self.enabled_groups

    def request_signature(self, signature_request):
        signature_request.signature_type = SignatureRequest.Type.QUALIFIED
        signature_request.status = SignatureRequest.Status.REQUESTED
        signature_request.provider_reference = "fake-ref"
        signature_request.action_url = "https://signing.example.com/fake-ref"
        signature_request.timeout = timezone.now() + timedelta(minutes=2)

    def poll_signature(self, signature_request):
        signature_request.status = SignatureRequest.Status.DONE
        signature_request.provider_status = "signed"

    def fetch_final_state(self, signature_request):
        signature_request.status = SignatureRequest.Status.TIMEOUT

    def stamp(self, signature_request, data):
        signature_request.signature_type = self.stamp_type
        signature_request.status = SignatureRequest.Status.DONE
        Signature.objects.create(
            signed_file=signature_request.source_file,
            signature_request=signature_request,
            kind=signature_request.kind,
            signature_type=self.stamp_type,
            signer_name="Fake Seal",
            signed_at=timezone.now(),
            signature_hash="fake-hash",
            created_by_user=signature_request.created_by_user,
            created_by_group=signature_request.created_by_group,
        )
