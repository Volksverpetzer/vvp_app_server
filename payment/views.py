"""Contains the views for the payment functionality."""

import logging
import os

import stripe
from django.http import HttpRequest, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

logger = logging.getLogger(__name__)


# Every call creates a new PaymentIntent, so the reply must never be cached:
# the app sends a GET, which EdgeCacheControlMiddleware would otherwise mark
# public, and Bunny would hand one client_secret to every donor choosing the
# same amount within five minutes.
@never_cache
@csrf_exempt
def paymentIntent(request: HttpRequest):
    """Create a Payment Intent.

    Args:
        request : GET Request

    Returns:
       JsonResponse: client_secret and amount, or a 502 if Stripe refuses
    """
    amount = request.GET.get("amount")
    if amount is None or amount not in ["3", "5", "10", "25", "50", "100"]:
        amount = 500
    else:
        amount = int(amount) * 100
    # get stripe secret key from environment variable
    stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
    try:
        intent = stripe.PaymentIntent.create(
            amount=amount,
            currency="eur",
        )
    except stripe.StripeError as error:
        # One line without a traceback, so a log alert can match on it.
        logger.error(
            "Stripe payment intent failed: %s: %s", type(error).__name__, error
        )
        return JsonResponse({"error": "Payment provider error"}, status=502)
    client_secret = intent.client_secret
    return JsonResponse({"client_secret": client_secret, "amount": amount})
