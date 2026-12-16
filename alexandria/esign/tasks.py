from celery.utils.log import get_task_logger
from django.db import transaction

from alexandria.esign import api
from alexandria.esign.models import SignatureRequest
from celery import shared_task

logger = get_task_logger(__name__)


@shared_task
def cleanup_expired_signature_requests():
    """Finish the requests the frontend stopped polling after their timeout.

    Run it periodically with Celery beat. Sets requests past their timeout to
    `expired`, then fetches the final state of all expired ones: the user may
    have confirmed in the meantime, e.g. after closing the browser. See
    `api.fetch_final_state`.
    """
    for pk in SignatureRequest.objects.expired().values_list("pk", flat=True):
        with transaction.atomic():
            # Skip requests a poll is handling right now
            signature_request = (
                SignatureRequest.objects.expired()
                .select_for_update(skip_locked=True)
                .filter(pk=pk)
                .first()
            )
            if signature_request:
                api.end_expired_request(signature_request)

    pks = SignatureRequest.objects.awaiting_final_check().values_list("pk", flat=True)
    for pk in pks:
        with transaction.atomic():
            signature_request = (
                SignatureRequest.objects.awaiting_final_check()
                .select_for_update(skip_locked=True)
                .filter(pk=pk)
                .first()
            )
            if signature_request is None:
                continue

            api.fetch_final_state(signature_request)
            logger.info(
                "Signature request %s ended with status %s",
                signature_request.pk,
                signature_request.status,
            )
