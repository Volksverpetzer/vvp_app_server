import os
from unittest import mock

import stripe
from django.test import Client, TestCase

# Create your tests here.
# Django test case


class PaymentTestCase(TestCase):
    def setUp(self):
        # Initialize the client
        self.client = Client(enforce_csrf_checks=True)

        # Mock the environment variable for Stripe API key
        self.env_patcher = mock.patch.dict(
            os.environ, {"STRIPE_SECRET_KEY": "mock_stripe_key"}
        )  # nosec
        self.env_patcher.start()

        # Set up the mock for stripe.PaymentIntent.create
        self.stripe_payment_intent_patcher = mock.patch("stripe.PaymentIntent.create")
        self.mock_payment_intent = self.stripe_payment_intent_patcher.start()

        # Set up the mock for stripe.ApplePayDomain.create
        self.stripe_apple_pay_patcher = mock.patch("stripe.ApplePayDomain.create")
        self.mock_apple_pay = self.stripe_apple_pay_patcher.start()

        # Configure the mock to return a predefined response
        self.mock_payment_intent.return_value = mock.MagicMock(
            client_secret="mock_client_secret"
        )

    def tearDown(self):
        # Stop all the patchers
        self.stripe_payment_intent_patcher.stop()
        self.stripe_apple_pay_patcher.stop()
        self.env_patcher.stop()

    def test_payment(self):
        response = self.client.post("/paymentIntent")
        # check if the response is 200 OK.
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue("client_secret" in data)
        self.assertEqual(data["amount"], 500)

        # Verify the mock was called with the expected arguments
        self.mock_payment_intent.assert_called_with(amount=500, currency="eur")

        # Reset the mock for the next test
        self.mock_payment_intent.reset_mock()

        response = self.client.post("/paymentIntent?amount=3")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue("client_secret" in data)
        self.assertEqual(data["amount"], 300)

        # Verify the mock was called with the expected arguments for amount=3
        self.mock_payment_intent.assert_called_with(amount=300, currency="eur")

    def test_payment_intent_is_never_cached(self):
        # The app requests it with GET; a cacheable reply would let the CDN
        # serve one client_secret to several donors.
        response = self.client.get("/paymentIntent?amount=3")
        self.assertEqual(response.status_code, 200)
        cache_control = response["Cache-Control"]
        self.assertIn("no-store", cache_control)
        self.assertIn("private", cache_control)
        self.assertNotIn("public", cache_control)

    def test_malicious_payment(self):
        # Test with extremely large amount
        response = self.client.post("/paymentIntent?amount=100000")
        data = response.json()
        self.assertTrue("client_secret" in data)
        self.assertEqual(data["amount"], 500)  # Should default to 500

        # Verify the mock was called with the default amount
        self.mock_payment_intent.assert_called_with(amount=500, currency="eur")

        # Reset the mock for the next test
        self.mock_payment_intent.reset_mock()

        # Test with negative amount
        response = self.client.post("/paymentIntent?amount=-5")
        data = response.json()
        self.assertTrue("client_secret" in data)
        self.assertEqual(data["amount"], 500)  # Should default to 500

        # Verify the mock was called with the default amount
        self.mock_payment_intent.assert_called_with(amount=500, currency="eur")

    def test_web_payment(self):
        # Test with web parameter
        response = self.client.post("/paymentIntent?web=true")
        data = response.json()
        self.assertTrue("client_secret" in data)
        self.assertEqual(data["amount"], 500)

        # The domain is registered in Stripe once, not on every donation
        self.mock_apple_pay.assert_not_called()

        # Verify PaymentIntent.create was called
        self.mock_payment_intent.assert_called_with(amount=500, currency="eur")

    def test_stripe_error_is_logged_and_answers_502(self):
        self.mock_payment_intent.side_effect = stripe.AuthenticationError(
            "The API key provided does not allow requests from your IP address.",
            http_status=401,
        )
        with self.assertLogs("payment.views", level="ERROR") as logs:
            response = self.client.get("/paymentIntent?amount=25&web=true")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"error": "Payment provider error"})
        self.assertIn("no-store", response["Cache-Control"])
        # One line without a traceback, so an alert can match on it
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("\n", logs.output[0])
        self.assertIn("Stripe payment intent failed", logs.output[0])
        self.assertIn("AuthenticationError", logs.output[0])
        self.assertIn("does not allow requests from your IP", logs.output[0])
