import unittest

import httpx
import openai

from client.stop import Stop, get_retry_after, read_error, read_finish_reason

REQUEST = httpx.Request("POST", "http://model.test")


def error(status: int | None, message: str = "", code=None, headers=None):
    body = {"message": message, "code": code}
    if status is None:
        return openai.APIError(message, REQUEST, body=body)
    response = httpx.Response(status, request=REQUEST, headers=headers)
    kind = openai.RateLimitError if status == 429 else openai.APIStatusError
    return kind(message, response=response, body=body)


class FinishReasonTests(unittest.TestCase):
    def test_reasons(self):
        # reason, text, calls
        cases = {
            ("stop", True, False): Stop.DONE,
            ("end_turn", True, False): Stop.DONE,
            ("stop", True, True): Stop.TOOL_CALLS,
            ("tool_calls", False, True): Stop.TOOL_CALLS,
            ("tool_calls", True, False): Stop.CUT_OFF,
            ("tool_calls", False, False): Stop.EMPTY,
            ("stop", False, False): Stop.EMPTY,
            ("length", True, False): Stop.CUT_OFF,
            ("length", False, False): Stop.CUT_OFF,
            ("length", False, True): Stop.CUT_OFF,
            (None, True, False): Stop.CUT_OFF,
            ("content_filter", True, False): Stop.FILTERED,
            ("error", False, False): Stop.RETRYABLE,
            ("something_new", True, False): Stop.FAILED,
        }
        for arguments, expected in cases.items():
            with self.subTest(arguments):
                self.assertEqual(read_finish_reason(*arguments), expected)


class ErrorTests(unittest.TestCase):
    def test_errors(self):
        too_long = "This model's maximum context length is 8000 tokens"
        cases = [
            (openai.APIConnectionError(request=REQUEST), Stop.RETRYABLE),
            (openai.APITimeoutError(request=REQUEST), Stop.RETRYABLE),
            (httpx.ReadError("reset"), Stop.RETRYABLE),
            (error(429, "Rate limit: tokens per minute"), Stop.RETRYABLE),
            (error(429, "limit of context length tokens per minute"), Stop.RETRYABLE),
            (error(429, "x", code="insufficient_quota"), Stop.FAILED),
            (error(402, "Insufficient credits"), Stop.FAILED),
            (error(500), Stop.RETRYABLE),
            (error(503), Stop.RETRYABLE),
            (error(401), Stop.AUTH),
            (error(403), Stop.AUTH),
            (error(404, "No such model"), Stop.FAILED),
            (error(400, "Unknown field"), Stop.FAILED),
            (error(400, too_long), Stop.OVERFLOW),
            (error(400, "x", code="context_length_exceeded"), Stop.OVERFLOW),
            (error(413, "Prompt is too long"), Stop.OVERFLOW),
            # Inside a stream
            (error(None, "Provider returned error", code=502), Stop.RETRYABLE),
            (error(None, "Provider returned error"), Stop.RETRYABLE),
            (error(None, too_long), Stop.OVERFLOW),
            (error(None, "bad key", code="401"), Stop.AUTH),
            (error(None, "bad field", code=400), Stop.FAILED),
            # Mistakes in this program
            (KeyError("x"), Stop.FAILED),
        ]
        for problem, expected in cases:
            with self.subTest(f"{type(problem).__name__} {problem}"):
                self.assertEqual(read_error(problem, str(problem)), expected)

    def test_retry_after(self):
        self.assertEqual(get_retry_after(error(429, headers={"retry-after": "7"})), 7)
        date = {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}
        for other in (error(429), error(429, headers=date), error(None), KeyError()):
            self.assertIsNone(get_retry_after(other))
